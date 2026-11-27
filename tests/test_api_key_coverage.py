"""With API_KEY set, every route that returns filing data needs the key. Sockets take it as ?api_key=."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import app
from backend.config.settings import get_settings
from ingestion_support import fake_aws, fake_llm, make_pdf, stored, task_store  # noqa: F401

KEY = "s3cret"


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "API_KEY", KEY)


def upload(client):
    return client.post("/api/upload", headers={"X-API-Key": KEY},
                       files={"file": ("tesla-2023-10k.pdf", make_pdf(), "application/pdf")})


def assert_rejected_before_any_data(ws):
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == 4401


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}], ids=["missing", "wrong"])
def test_metrics_need_the_key(api_key, headers):
    assert TestClient(app).get("/api/metrics", headers=headers).status_code == 401


def test_metrics_and_task_status_accept_the_key(api_key, task_store):
    client = TestClient(app)
    assert client.get("/api/metrics", headers={"X-API-Key": KEY}).status_code == 200
    task_store.create_task("t1", "a.pdf")
    assert client.get("/api/tasks/t1").status_code == 401
    assert client.get("/api/tasks/t1", headers={"X-API-Key": KEY}).json()["status"] == "queued"


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}], ids=["missing", "wrong"])
def test_company_search_needs_the_key(api_key, headers):
    assert TestClient(app).post("/api/ingest/company", json={"company": "Apple"}, headers=headers).status_code == 401


def test_dashboard_page_stays_public(api_key):
    assert TestClient(app).get("/").status_code == 200


def test_unauthenticated_status_listener_receives_nothing(api_key, task_store, fake_aws, fake_llm, stored):
    fake_llm()
    client = TestClient(app)
    with client.websocket_connect("/ws/status") as ws:
        assert upload(client).status_code == 200
        assert_rejected_before_any_data(ws)


def test_status_listener_with_the_key_gets_updates(api_key, task_store, fake_aws, fake_llm, stored):
    fake_llm()
    client = TestClient(app)
    with client.websocket_connect(f"/ws/status?api_key={KEY}") as ws:
        task_id = upload(client).json()["task_id"]
        assert ws.receive_json()["task_id"] == task_id


@pytest.mark.parametrize("query", ["", "?api_key=wrong"], ids=["missing", "wrong"])
def test_task_socket_needs_the_key(api_key, task_store, query):
    task_store.create_task("t1", "a.pdf")
    with TestClient(app).websocket_connect(f"/ws/ingestion/t1{query}") as ws:
        assert_rejected_before_any_data(ws)


def test_task_socket_accepts_the_key_as_query_param(api_key, task_store):
    task_store.create_task("t1", "a.pdf")
    with TestClient(app).websocket_connect(f"/ws/ingestion/t1?api_key={KEY}") as ws:
        assert ws.receive_json()["status"] == "queued"
