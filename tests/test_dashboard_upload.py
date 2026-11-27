"""The upload modal posts to /api/upload with the owner's key and shows the backend's real task state."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.routes import ingestion
from dashboard_page import needs_node, run_page
from ingestion_support import fake_aws, make_pdf, task_store  # noqa: F401

pytestmark = needs_node
KEY = "s3cret"

START = """
const fi = __h.byId('modalFileInput');
fi.value = 'C:\\\\fakepath\\\\tesla-2023-10k.pdf';
fi.files = [{name: 'tesla-2023-10k.pdf', size: 2048}];
openUploadModal();
handleFileSelected({target: fi});
// Clicks "Ingest" and lets the request and any short page timers run.
const upload = async () => { const p = uploadSelectedFile(); await __h.flush(); __h.tick(2000); await __h.flush(); return p; };
"""

STATE = """
return {
  calls: __h.fetchCalls.filter(c => c.url !== '/api/metrics').map(c => ({url: c.url, method: c.opts.method || 'GET', headers: c.opts.headers || {}})),
  sockets: __h.sockets.map(s => s.url),
  label: __h.text('ingestStatusLabel'), percent: __h.text('ingestPercent'),
  bar: __h.byId('ingestProgressBar').style.width, alerts: __h.alerts,
  submitDisabled: __h.byId('btnSubmitIngest').disabled, fileValue: __h.byId('modalFileInput').value,
};
"""


@pytest.fixture
def backend(task_store, fake_aws, monkeypatch):
    """The real upload and task routes over an in-memory task store; the pipeline doesn't run."""
    monkeypatch.setattr(ingestion, "process_document_pipeline", lambda **kw: None)
    monkeypatch.setattr("backend.database.metrics.get_metrics", lambda: [])
    client = TestClient(app)

    class Backend:
        page = client.get("/").text

        def upload(self):
            res = client.post("/api/upload", files={"file": ("tesla-2023-10k.pdf", make_pdf(), "application/pdf")})
            assert res.status_code == 200, res.text
            return res.json()

        def task(self, task_id, status, progress, message, data=None):
            if status != "queued":
                task_store.update_task(task_id, status, progress, message, data)
            return client.get(f"/api/tasks/{task_id}").json()
    return Backend()


def run_upload(backend, tmp_path, scenario, **spec):
    return run_page(backend.page, START + scenario + STATE, tmp_path, localStorage={"api_key": KEY}, **spec)


def respond_once(status, body):
    return f"__h.setFetch(() => __h.respond({status}, {json.dumps(body)}));"


def test_upload_posts_the_file_to_api_upload_with_the_key(backend, tmp_path):
    res = run_upload(backend, tmp_path, respond_once(200, backend.upload()) + "await upload();")
    assert res["calls"][0] == {"url": "/api/upload", "method": "POST", "headers": {"X-API-Key": KEY}}


def test_key_from_the_page_url_is_used_and_remembered(backend, tmp_path):
    scenario = respond_once(200, backend.upload()) + "await upload(); const stored = __h.localStorage.api_key;"
    res = run_page(backend.page, START + scenario + STATE.replace("return {", "return {stored,"), tmp_path,
                   search="?api_key=from-url")
    assert res["calls"][0]["headers"] == {"X-API-Key": "from-url"}
    assert res["stored"] == "from-url"


@pytest.mark.parametrize("status, body, shown", [
    (401, {"detail": "Unauthorized: Missing or invalid 'X-API-Key' header."}, "Missing or invalid 'X-API-Key' header"),
    (400, {"detail": "Only PDF documents are supported."}, "Only PDF documents are supported."),
    (429, {"error": "Rate limit exceeded: 10 per 1 minute"}, "Rate limit exceeded: 10 per 1 minute"),
    (503, {"detail": "Task store unavailable: the database is unreachable."}, "Task store unavailable"),
], ids=["401", "400", "429", "503"])
def test_upload_error_shows_the_backend_reason(backend, tmp_path, status, body, shown):
    res = run_upload(backend, tmp_path, respond_once(status, body) + "await upload(); __h.tick(5000);")
    assert shown in res["label"] and str(status) in res["label"], res["label"]
    assert res["sockets"] == [] and res["alerts"] == []
    assert res["submitDisabled"] is False


def test_network_failure_is_shown_as_a_failure(backend, tmp_path):
    scenario = "__h.setFetch(() => Promise.reject(new TypeError('Failed to fetch'))); await upload();"
    res = run_upload(backend, tmp_path, scenario)
    assert "Failed to fetch" in res["label"] and "failed" in res["label"].lower(), res["label"]


def test_progress_comes_from_the_task_socket(backend, tmp_path):
    up = backend.upload()
    task_id = up["task_id"]
    queued = backend.task(task_id, "queued", 0, None)
    parsing = backend.task(task_id, "parsing", 10, "Parsing financial document...")
    scenario = respond_once(200, up) + f"""
await upload(); __h.tick(5000);
const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(queued)});
const atQueued = __h.text('ingestPercent');
__h.wsSend(ws, {json.dumps(parsing)});
"""
    res = run_upload(backend, tmp_path, scenario + "const r0 = {atQueued};" + STATE.replace("return {", "return {...r0,"))
    assert res["sockets"] == [f"ws://testserver/ws/ingestion/{task_id}?api_key={KEY}"]
    assert res["atQueued"] == "0%"
    assert ("Parsing financial document..." in res["label"], res["percent"], res["bar"]) == (True, "10%", "10%")
    assert res["alerts"] == []


def test_completed_task_shows_what_was_extracted(backend, tmp_path):
    up = backend.upload()
    done = backend.task(up["task_id"], "completed", 100, "Document ingestion and KPI extraction completed successfully!",
                        {"company": "Tesla", "year": "2023"})
    scenario = respond_once(200, up) + f"""
await upload();
const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(done)}); __h.wsClose(ws, 1000);
"""
    res = run_upload(backend, tmp_path, scenario)
    assert "completed" in res["label"].lower() and "Tesla" in res["label"] and "2023" in res["label"], res["label"]
    assert res["percent"] == "100%"
    assert [c["url"] for c in res["calls"]] == ["/api/upload"]


def test_failed_task_shows_the_backend_failure(backend, tmp_path):
    up = backend.upload()
    failed = backend.task(up["task_id"], "failed", 30, "Ingestion failed: LLM unavailable")
    scenario = respond_once(200, up) + f"""
await upload();
const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(failed)}); __h.wsClose(ws, 1000);
"""
    res = run_upload(backend, tmp_path, scenario)
    assert "Ingestion failed: LLM unavailable" in res["label"], res["label"]
    assert "completed" not in res["label"].lower()
    assert res["submitDisabled"] is False


def test_polls_the_task_when_the_socket_fails(backend, tmp_path):
    up = backend.upload()
    task_id = up["task_id"]
    parsing = backend.task(task_id, "parsing", 10, "Parsing financial document...")
    done = backend.task(task_id, "completed", 100, "Document ingestion and KPI extraction completed successfully!",
                        {"company": "Tesla", "year": "2023"})
    scenario = respond_once(200, up) + f"""
await upload();
__h.wsClose(__h.sockets[0], 1006);
__h.setFetch(() => __h.respond(200, {json.dumps(parsing)}));
__h.tick(1); await __h.flush();
const midLabel = __h.text('ingestStatusLabel');
__h.setFetch(() => __h.respond(200, {json.dumps(done)}));
__h.tick(5000); await __h.flush(); __h.tick(5000); await __h.flush();
const r0 = {{midLabel}};
"""
    res = run_upload(backend, tmp_path, scenario + STATE.replace("return {", "return {...r0,"))
    polls = [c for c in res["calls"] if c["url"] == f"/api/tasks/{task_id}"]
    assert polls and all(c["headers"] == {"X-API-Key": KEY} for c in polls)
    assert "Parsing financial document..." in res["midLabel"]
    assert "completed" in res["label"].lower() and res["percent"] == "100%"
    assert len(polls) == 2, "polling continues after a terminal state"


def poll_after_socket_drop(backend, tmp_path, answers):
    """Drops the task socket, then answers each poll with the next of `answers` ([status, body]), repeating the last."""
    up = backend.upload()
    scenario = respond_once(200, up) + f"""
await upload();
__h.wsClose(__h.sockets[0], 1006);
const answers = {json.dumps(answers)};
__h.setFetch(() => __h.respond(...(answers.length > 1 ? answers.shift() : answers[0])));
for (let i = 0; i < 12; i++) {{ __h.tick(60000); await __h.flush(); }}
"""
    res = run_upload(backend, tmp_path, scenario + STATE)
    return res, len([c for c in res["calls"] if c["url"] == f"/api/tasks/{up['task_id']}"])


def test_polling_rides_out_a_transient_server_error(backend, tmp_path):
    done = {"task_id": "t", "status": "completed", "progress": 100, "message": "ok",
            "data": {"company": "Tesla", "year": "2023"}}
    res, polls = poll_after_socket_drop(backend, tmp_path, [[503, {"detail": "Task store unavailable"}], [200, done]])
    assert "completed" in res["label"].lower() and res["percent"] == "100%", res["label"]
    assert polls == 2


def test_polling_gives_up_after_repeated_server_errors(backend, tmp_path):
    res, polls = poll_after_socket_drop(backend, tmp_path, [[503, {"detail": "Task store unavailable"}]])
    assert "Lost track of the task" in res["label"] and "503" in res["label"], res["label"]
    assert polls == 5


def test_polling_stops_at_once_on_a_404(backend, tmp_path):
    res, polls = poll_after_socket_drop(backend, tmp_path, [[404, {"detail": "Unknown task"}]])
    assert "Lost track of the task" in res["label"] and "Unknown task" in res["label"], res["label"]
    assert polls == 1


def test_closing_the_modal_mid_upload_keeps_the_outcome(backend, tmp_path):
    up = backend.upload()
    done = backend.task(up["task_id"], "completed", 100, "Document ingestion and KPI extraction completed successfully!",
                        {"company": "Tesla", "year": "2023"})
    scenario = f"""
let resolve; __h.setFetch(() => new Promise(r => {{ resolve = r; }}));
const p = uploadSelectedFile(); await __h.flush();
closeUploadModal();
resolve({{ok: true, status: 200, json: async () => ({json.dumps(up)})}});
await __h.flush(); const timerErr = __h.tick(2000); await __h.flush(); await p;
const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(done)}); __h.wsClose(ws, 1000);
const r0 = {{timerErr}};
"""
    res = run_upload(backend, tmp_path, scenario + STATE.replace("return {", "return {...r0,"))
    assert res["timerErr"] is None
    assert len(res["alerts"]) == 1 and "Tesla" in res["alerts"][0], res["alerts"]
    assert "completed" in res["label"].lower()


def test_closing_the_modal_resets_the_file_input(backend, tmp_path):
    res = run_upload(backend, tmp_path, "closeUploadModal();")
    assert res["fileValue"] == ""
