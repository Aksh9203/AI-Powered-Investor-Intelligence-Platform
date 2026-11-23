"""AWS mode is explicit (STEP_FUNCTIONS_STATE_MACHINE_ARN set) and never double-processes;
local mode never touches AWS. AWS progress arrives through POST /api/tasks/{id}/events."""
import os
import sys

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import app
from backend.ingestion.s3_upload import s3_uploader
from backend.ingestion.step_functions_trigger import step_functions_trigger
from backend.routes import ingestion
from ingestion_support import fake_aws, fake_llm, make_pdf, pg, stored, task_store  # noqa: F401

FAKE_ARN = "arn:aws:states:us-east-1:000000000000:stateMachine:fake"


def upload(client, name="tesla-2023-10k.pdf", **kw):
    return client.post("/api/upload", files={"file": (name, make_pdf(), "application/pdf")}, **kw)


@pytest.fixture
def aws_mode(fake_aws, monkeypatch):
    monkeypatch.setattr(step_functions_trigger, "state_machine_arn", FAKE_ARN)
    local_runs = []
    monkeypatch.setattr(ingestion, "process_document_pipeline", lambda **kw: local_runs.append(kw))
    return (*fake_aws, local_runs)


def saved_files(tmp_path):
    return [f for _, _, files in os.walk(tmp_path) for f in files]


def test_local_mode_never_creates_an_aws_client(task_store, fake_aws, fake_llm, stored, monkeypatch, tmp_path):
    fake_llm()

    def no_aws(*a, **kw):
        raise AssertionError(f"boto3.client{a} called in local mode")
    monkeypatch.setattr(boto3, "client", no_aws)
    monkeypatch.setattr(s3_uploader, "_s3_client", None)
    monkeypatch.setattr(step_functions_trigger, "_client", None)
    res = upload(TestClient(app))
    assert res.status_code == 200, res.text
    task = task_store.get_task(res.json()["task_id"])
    assert (task["mode"], task["status"]) == ("local", "completed")
    assert len(saved_files(tmp_path)) == 1


def test_aws_mode_starts_execution_and_skips_local_worker(task_store, aws_mode):
    s3, sfn, local_runs = aws_mode
    res = upload(TestClient(app))
    assert res.status_code == 200, res.text
    assert (len(s3.calls), len(sfn.calls), local_runs) == (1, 1, [])
    task = task_store.get_task(res.json()["task_id"])
    assert (task["mode"], task["status"]) == ("aws", "queued")
    assert task["execution_arn"].startswith("arn:aws:states:")
    assert res.json()["s3_uri"].startswith("s3://")


def test_aws_mode_s3_failure_is_502_without_local_fallback(task_store, aws_mode, tmp_path):
    s3, sfn, local_runs = aws_mode
    s3.error = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutObject")
    res = upload(TestClient(app, raise_server_exceptions=False))
    assert res.status_code == 502
    assert "S3" in res.json()["detail"]
    assert (sfn.calls, local_runs, saved_files(tmp_path)) == ([], [], [])
    (task,) = task_store.rows.values()
    assert task["status"] == "failed"


def test_aws_mode_start_execution_failure_is_502(task_store, aws_mode):
    s3, sfn, local_runs = aws_mode
    sfn.error = EndpointConnectionError(endpoint_url="https://states.us-east-1.amazonaws.com")
    res = upload(TestClient(app, raise_server_exceptions=False))
    assert res.status_code == 502
    assert "Step Functions" in res.json()["detail"]
    assert local_runs == []
    (task,) = task_store.rows.values()
    assert task["status"] == "failed"


def test_events_drive_task_state_like_local_progress(task_store, aws_mode):
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    res = client.post(f"/api/tasks/{task_id}/events",
                      json={"status": "parsing", "progress": 10, "message": "Lambda parsing"})
    assert res.status_code == 200, res.text
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == "parsing"
    client.post(f"/api/tasks/{task_id}/events",
                json={"status": "completed", "progress": 100, "message": "Done", "data": {"company": "Tesla"}})
    with client.websocket_connect(f"/ws/ingestion/{task_id}") as ws:
        msg = ws.receive_json()
        assert (msg["status"], msg["data"], msg["mode"]) == ("completed", {"company": "Tesla"}, "aws")
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000


@pytest.mark.parametrize("body", [
    {"status": "done", "progress": 100},
    {"status": "parsing", "progress": 150},
    {"status": "parsing"},
])
def test_events_reject_invalid_payloads(task_store, body):
    task_store.create_task("t1", "a.pdf", mode="aws")
    assert TestClient(app).post("/api/tasks/t1/events", json=body).status_code == 422
    assert task_store.get_task("t1")["status"] == "queued"


def test_events_for_unknown_task_are_404(task_store):
    res = TestClient(app).post("/api/tasks/nope/events", json={"status": "parsing", "progress": 10})
    assert res.status_code == 404


def test_events_cannot_leave_a_terminal_state(task_store):
    task_store.create_task("t1", "a.pdf", mode="aws")
    client = TestClient(app)
    assert client.post("/api/tasks/t1/events", json={"status": "failed", "progress": 30}).status_code == 200
    res = client.post("/api/tasks/t1/events", json={"status": "completed", "progress": 100})
    assert res.status_code == 409
    assert task_store.get_task("t1")["status"] == "failed"


def test_events_require_api_key(task_store, monkeypatch):
    monkeypatch.setattr(sys.modules["backend.config.security"].settings, "API_KEY", "s3cret")
    task_store.create_task("t1", "a.pdf", mode="aws")
    client = TestClient(app)
    body = {"status": "parsing", "progress": 10}
    assert client.post("/api/tasks/t1/events", json=body).status_code == 401
    assert client.post("/api/tasks/t1/events", json=body, headers={"X-API-Key": "s3cret"}).status_code == 200


# ---------------------------------------------------------------- against a real Postgres

def test_pg_aws_task_round_trip(pg, aws_mode):
    import backend.database.tasks as tasks
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    row = tasks.get_task(task_id)
    assert (row["mode"], row["status"]) == ("aws", "queued") and row["execution_arn"].startswith("arn:aws:states:")
    assert client.post(f"/api/tasks/{task_id}/events",
                       json={"status": "completed", "progress": 100, "data": {"revenue": 1}}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/events", json={"status": "parsing", "progress": 10}).status_code == 409
    assert tasks.get_task(task_id)["data"] == {"revenue": 1}
