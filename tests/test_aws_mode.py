"""AWS mode is explicit (STEP_FUNCTIONS_STATE_MACHINE_ARN set) and never double-processes;
local mode never touches AWS. In AWS mode the task lives in DynamoDB, where the state machine
records progress, and the API and WebSocket read it from there."""
import json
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
from ingestion_support import (dynamo, dynamo_item, fake_aws, fake_llm, make_pdf, stored,  # noqa: F401
                               task_store)

FAKE_ARN = "arn:aws:states:us-east-1:000000000000:stateMachine:fake"


def upload(client, name="tesla-2023-10k.pdf", **kw):
    return client.post("/api/upload", files={"file": (name, make_pdf(), "application/pdf")}, **kw)


@pytest.fixture
def aws_mode(fake_aws, dynamo, monkeypatch):
    """AWS mode on fake S3 and Step Functions and a stubbed DynamoDB. Every AWS call lands in dynamo.sent, in order."""
    s3, sfn = fake_aws
    monkeypatch.setattr(step_functions_trigger, "state_machine_arn", FAKE_ARN)
    local_runs = []
    monkeypatch.setattr(ingestion, "process_document_pipeline", lambda **kw: local_runs.append(kw))
    for label, fake, method in (("S3.PutObject", s3, "put_object"), ("StartExecution", sfn, "start_execution")):
        real = getattr(fake, method)
        monkeypatch.setattr(fake, method, lambda real=real, label=label, **kw: dynamo.sent.append((label, kw)) or real(**kw))
    return s3, sfn, dynamo, local_runs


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


def test_aws_mode_records_the_task_in_dynamodb_then_starts_the_run(aws_mode):
    s3, sfn, dynamo, local_runs = aws_mode
    dynamo.stub.add_response("put_item", {})
    dynamo.stub.add_response("update_item", {})
    client = TestClient(app)
    res = upload(client)
    assert res.status_code == 200, res.text
    task_id = res.json()["task_id"]
    assert [op for op, _ in dynamo.sent] == ["PutItem", "S3.PutObject", "StartExecution", "UpdateItem"]
    assert local_runs == []
    put, s3_put, start, stored_run = (params for _, params in dynamo.sent)
    assert put["Item"]["task_id"] == {"S": task_id} and put["Item"]["status"] == {"S": "queued"}
    assert json.loads(start["input"]) == {"task_id": task_id, "bucket": s3_put["Bucket"], "key": s3_put["Key"],
                                          "filename": "tesla-2023-10k.pdf"}
    arn = "arn:aws:states:us-east-1:000000000000:execution:fake:" + start["name"]
    assert {":arn": {"S": arn}, ":key": {"S": s3_put["Key"]}}.items() <= stored_run["ExpressionAttributeValues"].items()
    assert res.json()["s3_uri"] == f"s3://{s3_put['Bucket']}/{s3_put['Key']}"

    dynamo.stub.add_response("get_item", {"Item": dynamo_item(task_id, status="parsing", progress=10,
                                                              message="Parsing financial document...",
                                                              execution_arn=arn)})
    body = client.get(f"/api/tasks/{task_id}").json()
    assert (body["task_id"], body["mode"], body["status"], body["progress"], body["execution_arn"]) == (
        task_id, "aws", "parsing", 10, arn)


def failed_update(dynamo):
    ((_, params),) = [(op, p) for op, p in dynamo.sent if op == "UpdateItem"]
    return params["ExpressionAttributeValues"]


def test_aws_mode_s3_failure_is_502_and_marks_the_task_failed(aws_mode, tmp_path):
    s3, sfn, dynamo, local_runs = aws_mode
    s3.error = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutObject")
    dynamo.stub.add_response("put_item", {})
    dynamo.stub.add_response("update_item", {})
    res = upload(TestClient(app, raise_server_exceptions=False))
    assert res.status_code == 502
    assert "S3" in res.json()["detail"]
    assert (sfn.calls, local_runs, saved_files(tmp_path)) == ([], [], [])
    values = failed_update(dynamo)
    assert values[":status"] == {"S": "failed"} and "S3" in values[":message"]["S"]


def test_aws_mode_start_execution_failure_is_502_and_marks_the_task_failed(aws_mode):
    s3, sfn, dynamo, local_runs = aws_mode
    sfn.error = EndpointConnectionError(endpoint_url="https://states.us-east-1.amazonaws.com")
    dynamo.stub.add_response("put_item", {})
    dynamo.stub.add_response("update_item", {})
    res = upload(TestClient(app, raise_server_exceptions=False))
    assert res.status_code == 502
    assert "Step Functions" in res.json()["detail"]
    assert local_runs == []
    assert failed_update(dynamo)[":status"] == {"S": "failed"}


def test_websocket_streams_dynamodb_changes_until_terminal(aws_mode, monkeypatch):
    _, _, dynamo, _ = aws_mode
    monkeypatch.setattr(sys.modules["backend.routes.websocket"], "POLL_SECONDS", 0.01)
    # Successive reads as the state machine moves the item along.
    for item in (dynamo_item(), dynamo_item(), dynamo_item(status="parsing", progress=10, message="Parsing"),
                 dynamo_item(status="completed", progress=100, message="Done", data={"company": "Tesla"})):
        dynamo.stub.add_response("get_item", {"Item": item})
    with TestClient(app).websocket_connect("/ws/ingestion/t1") as ws:
        assert ws.receive_json()["status"] == "queued"
        assert ws.receive_json()["status"] == "parsing"
        msg = ws.receive_json()
        assert (msg["status"], msg["data"], msg["mode"]) == ("completed", {"company": "Tesla"}, "aws")
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000


def test_progress_callback_endpoint_is_gone():
    assert TestClient(app).post("/api/tasks/t1/events", json={"status": "parsing", "progress": 10}).status_code == 404
