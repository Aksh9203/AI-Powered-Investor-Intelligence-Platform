"""Ingestion task state is persisted, queryable over HTTP and streamed over WebSockets."""
import asyncio
import json
import sys
import time
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from backend.app import app
from ingestion_support import (db_down, fake_aws, fake_llm, make_pdf, pg, stored, task_store)  # noqa: F401
from backend.routes import ingestion


def upload(client, pdf=None, name="tesla-2023-10k.pdf", **kw):
    return client.post("/api/upload", files={"file": (name, pdf or make_pdf(), "application/pdf")}, **kw)


@pytest.fixture
def fast_poll(monkeypatch):
    monkeypatch.setattr(sys.modules["backend.routes.websocket"], "POLL_SECONDS", 0.05)


def test_task_row_is_queued_before_work_starts(task_store, fake_aws, monkeypatch):
    seen = []
    monkeypatch.setattr(ingestion, "process_document_pipeline",
                        lambda task_id, **kw: seen.append(task_store.get_task(task_id)["status"]))
    task_id = upload(TestClient(app)).json()["task_id"]
    assert seen == ["queued"]
    assert task_store.get_task(task_id)["filename"] == "tesla-2023-10k.pdf"


def test_task_status_is_queryable_after_upload(task_store, fake_aws, fake_llm, stored):
    fake_llm()
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    res = client.get(f"/api/tasks/{task_id}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["task_id"], body["status"], body["progress"]) == (task_id, "completed", 100)
    assert body["data"]["company"] == "Tesla"


def test_failed_task_reports_reason(task_store, fake_aws, fake_llm, stored):
    fake_llm(fail_generate=True)
    client = TestClient(app)
    body = client.get(f"/api/tasks/{upload(client).json()['task_id']}").json()
    assert body["status"] == "failed"
    assert "LLM unavailable" in body["message"]


def test_unknown_task_is_404(task_store):
    assert TestClient(app).get("/api/tasks/no-such-task").status_code == 404


def test_task_endpoint_requires_api_key(task_store, monkeypatch):
    monkeypatch.setattr(sys.modules["backend.config.security"].settings, "API_KEY", "s3cret")
    task_store.create_task("t1", "a.pdf")
    client = TestClient(app)
    assert client.get("/api/tasks/t1").status_code == 401
    assert client.get("/api/tasks/t1", headers={"X-API-Key": "s3cret"}).status_code == 200


def test_upload_is_503_when_task_store_is_unreachable(db_down, fake_aws, fake_llm):
    llm = fake_llm()
    s3, _ = fake_aws
    res = upload(TestClient(app, raise_server_exceptions=False))
    assert res.status_code == 503
    assert "database" in res.json()["detail"].lower()
    assert (llm.generate_calls, s3.calls) == (0, [])


def test_update_rejects_unknown_status(db_down):
    import backend.database.tasks as tasks
    with pytest.raises(ValueError):
        tasks.update_task("t1", "done", 100, "ok")


def test_late_subscriber_gets_terminal_state_then_close(task_store, fake_aws, fake_llm, stored):
    fake_llm()
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    with client.websocket_connect(f"/ws/ingestion/{task_id}") as ws:
        msg = ws.receive_json()
        assert (msg["task_id"], msg["status"], msg["progress"]) == (task_id, "completed", 100)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000


def test_subscriber_sees_each_change_until_terminal(task_store, fast_poll):
    task_store.create_task("t1", "a.pdf")
    client = TestClient(app)
    with client.websocket_connect("/ws/ingestion/t1") as ws:
        assert ws.receive_json()["status"] == "queued"
        task_store.update_task("t1", "parsing", 10, "Parsing")
        assert ws.receive_json()["status"] == "parsing"
        task_store.update_task("t1", "completed", 100, "Done", {"company": "Tesla"})
        msg = ws.receive_json()
        assert (msg["status"], msg["data"]) == ("completed", {"company": "Tesla"})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000


def test_unknown_task_websocket_sends_error_and_closes(task_store):
    with TestClient(app).websocket_connect("/ws/ingestion/no-such-task") as ws:
        assert "error" in ws.receive_json()
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_global_status_channel_still_streams_pipeline_updates(task_store, fake_aws, fake_llm, stored):
    fake_llm()
    client = TestClient(app)
    with client.websocket_connect("/ws/status") as ws:
        task_id = upload(client).json()["task_id"]
        seen = []
        while not seen or seen[-1] not in ("completed", "failed"):
            msg = ws.receive_json()
            if msg["task_id"] == task_id:
                seen.append(msg["status"])
    assert seen == ["parsing", "extracting_kpis", "chunking_embedding", "saving_database", "completed"]


def test_upload_does_not_block_event_loop(task_store, fake_aws, fake_llm, stored):
    fake_llm(delay=1.0)

    async def main():
        gaps, done = [], False

        async def ticker():
            last = time.perf_counter()
            while not done:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now
        t = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post("/api/upload", files={"file": ("tesla-2023.pdf", make_pdf(), "application/pdf")})
        done = True
        await t
        return res, max(gaps)
    res, worst_gap = asyncio.run(main())
    assert task_store.get_task(res.json()["task_id"])["status"] == "completed"
    assert worst_gap < 0.25, f"event loop stalled for {worst_gap:.2f}s"


# ---------------------------------------------------------------- against a real Postgres

def test_pg_task_round_trip_is_json_safe(pg):
    import backend.database.tasks as tasks
    tasks.create_task("t1", "tesla-2023.pdf")
    queued = tasks.get_task("t1")
    assert (queued["status"], queued["progress"], queued["mode"], queued["data"]) == ("queued", 0, "local", None)
    tasks.update_task("t1", "completed", 100, "Done", {"company": "Tesla", "revenue": 1.5})
    done = tasks.get_task("t1")
    assert json.loads(json.dumps(done)) == done
    assert (done["status"], done["progress"], done["data"]) == ("completed", 100, {"company": "Tesla", "revenue": 1.5})
    assert datetime.fromisoformat(done["updated_at"]) >= datetime.fromisoformat(queued["updated_at"])
    assert tasks.get_task("missing") is None


@pytest.mark.parametrize("status, age_minutes, shown", [
    ("parsing", 10, "failed"), ("parsing", 2, "parsing"), ("completed", 180, "completed"), ("queued", 10, "queued"),
], ids=["stale", "fresh", "terminal", "queued waits for a thread"])
def test_pg_unfinished_task_with_no_recent_update_reads_as_failed(pg, status, age_minutes, shown):
    import backend.database.tasks as tasks
    tasks.create_task("t1", "tesla-2023.pdf")
    tasks.update_task("t1", status, 10, "Working")
    with pg.begin() as conn:
        conn.execute(text("UPDATE ingestion_tasks SET updated_at = now() - make_interval(mins => :m)"),
                     {"m": age_minutes})
    task = tasks.get_task("t1")
    assert (task["status"], task["progress"]) == (shown, 10)
    assert task["message"] == (tasks.ABANDONED if shown != status else "Working")
    with pg.connect() as conn:  # reported, not written back
        assert conn.execute(text("SELECT status FROM ingestion_tasks")).scalar_one() == status


def test_pg_touch_keeps_an_unfinished_task_alive_but_never_a_finished_one(pg):
    import backend.database.tasks as tasks
    tasks.create_task("t1", "a.pdf")
    tasks.create_task("t2", "b.pdf")
    tasks.update_task("t1", "parsing", 10, "Working")
    tasks.update_task("t2", "completed", 100, "Done")
    with pg.begin() as conn:
        conn.execute(text("UPDATE ingestion_tasks SET updated_at = now() - interval '1 hour'"))
    tasks.touch("t1")
    tasks.touch("t2")
    assert tasks.get_task("t1")["status"] == "parsing"
    with pg.connect() as conn:
        fresh = dict(conn.execute(text("SELECT task_id, now() - updated_at < interval '1 minute' "
                                       "FROM ingestion_tasks")).all())
    assert fresh == {"t1": True, "t2": False}


def test_local_pipeline_touches_its_task_while_it_runs(monkeypatch, fake_llm, stored):
    from ingestion_support import install_task_store
    fake_llm()
    store = install_task_store(monkeypatch)
    store.create_task("task-1", "tesla-2023-10k.pdf")
    monkeypatch.setattr(ingestion, "HEARTBEAT_SECONDS", 0.01)
    parse = ingestion.document_parser.parse_document_bytes
    monkeypatch.setattr(ingestion.document_parser, "parse_document_bytes",
                        lambda *a: (time.sleep(0.2), parse(*a))[1])  # a slow step, long enough for several beats
    ingestion.process_document_pipeline("task-1", make_pdf(), "tesla-2023-10k.pdf", {"document_id": "doc-1"})
    assert store.rows["task-1"]["status"] == "completed"
    time.sleep(0.05)  # let a beat already under way finish
    beats = len(store.touched)
    assert beats >= 2
    time.sleep(0.05)
    assert len(store.touched) == beats, "the heartbeat stops when the run ends"


def test_local_heartbeat_gives_up_after_its_cap(monkeypatch, fake_llm, stored):
    from ingestion_support import install_task_store
    fake_llm()
    store = install_task_store(monkeypatch)
    store.create_task("task-1", "tesla-2023-10k.pdf")
    monkeypatch.setattr(ingestion, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(ingestion, "MAX_HEARTBEATS", 3)  # a hung run must go stale eventually
    parse = ingestion.document_parser.parse_document_bytes
    monkeypatch.setattr(ingestion.document_parser, "parse_document_bytes",
                        lambda *a: (time.sleep(0.2), parse(*a))[1])
    ingestion.process_document_pipeline("task-1", make_pdf(), "tesla-2023-10k.pdf", {"document_id": "doc-1"})
    assert store.touched == ["task-1"] * 3


def test_pg_upload_then_query_and_subscribe(pg, fake_aws, fake_llm, monkeypatch):
    fake_llm()
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == "completed"
    with client.websocket_connect(f"/ws/ingestion/{task_id}") as ws:
        assert ws.receive_json()["data"]["company"] == "Tesla"


def test_pg_upload_task_and_metrics_use_the_configured_database(pg, fake_aws, fake_llm):
    fake_llm()
    client = TestClient(app)
    task_id = upload(client).json()["task_id"]
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == "completed"
    with pg.connect() as c:
        stored_status = c.execute(text("SELECT status FROM ingestion_tasks WHERE task_id = :t"), {"t": task_id}).scalar()
    assert stored_status == "completed"
    tesla = [row for row in client.get("/api/metrics").json() if row["company"] == "Tesla"]
    assert [(row["source"], row["year"], row["risk_factors"]) for row in tesla] == [("database", "2023", ["y"])]
