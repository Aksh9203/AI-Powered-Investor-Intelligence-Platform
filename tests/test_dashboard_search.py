"""The ribbon search box posts the company to /api/ingest/company and shows progress, saved data or the error under the box."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from dashboard_page import needs_node, run_page

pytestmark = needs_node
KEY = "s3cret"

STARTED = {"status": "started", "task_id": "t1", "mode": "local", "company": "NVIDIA CORP", "year": 2025,
           "file_name": "NVDA_2025_10k.htm", "websocket_url": "/ws/ingestion/t1"}
DONE = {"task_id": "t1", "status": "completed", "progress": 100, "message": "Document ingestion and KPI extraction completed successfully!",
        "data": {"company": "NVIDIA", "year": "2025"}}

STATE = """
return {
  calls: __h.fetchCalls.filter(c => c.url === '/api/ingest/company')
           .map(c => ({method: c.opts.method, headers: c.opts.headers || {}, body: JSON.parse(c.opts.body)})),
  metricsLoads: __h.fetchCalls.filter(c => c.url === '/api/metrics').length,
  sockets: __h.sockets.map(s => s.url),
  status: __h.text('searchStatus'), statusClass: __h.byId('searchStatus').className,
  hidden: __h.byId('searchStatus').classList.contains('hidden'),
  disabled: __h.byId('btnFetchInternet').disabled,
};
"""


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr("backend.database.metrics.get_metrics", lambda: [])
    return TestClient(app).get("/").text


def run_search(page, tmp_path, status, body, company="Nvidia", then=""):
    scenario = f"""
await __h.flush();
__h.byId('tickerInput').value = {json.dumps(company)};
__h.setFetch(url => url === '/api/ingest/company' ? __h.respond({status}, {json.dumps(body)}) : __h.respond(200, []));
await searchCompany(); await __h.flush();
{then}
""" + STATE
    return run_page(page, scenario, tmp_path, localStorage={"api_key": KEY}, routes={"/api/metrics": [200, []]})


def test_search_posts_the_company_with_the_key(page, tmp_path):
    res = run_search(page, tmp_path, 200, STARTED, company="  Nvidia ")
    assert res["calls"] == [{"method": "POST", "headers": {"X-API-Key": KEY, "Content-Type": "application/json"},
                             "body": {"company": "Nvidia"}}]


def test_exists_loads_saved_figures_without_a_task(page, tmp_path):
    res = run_search(page, tmp_path, 200, {"status": "exists", "company": "NVIDIA", "year": 2025})
    assert res["sockets"] == []
    assert "Already in the database: NVIDIA FY2025" in res["status"] and not res["hidden"]
    assert res["metricsLoads"] == 2 and res["disabled"] is False


def test_started_follows_the_task_and_reloads_metrics(page, tmp_path):
    then = f"const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(DONE)}); await __h.flush();"
    res = run_search(page, tmp_path, 200, STARTED, then=then)
    assert res["sockets"] == [f"ws://testserver/ws/ingestion/t1?api_key={KEY}"]
    assert "NVIDIA" in res["status"] and "2025" in res["status"] and "text-emerald-400" in res["statusClass"]
    assert res["metricsLoads"] == 2 and res["disabled"] is False


def test_progress_shows_under_the_box(page, tmp_path):
    parsing = {**DONE, "status": "parsing", "progress": 10, "message": "Parsing financial document...", "data": None}
    then = f"const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(parsing)});"
    res = run_search(page, tmp_path, 200, STARTED, then=then)
    assert "Parsing financial document..." in res["status"] and "10%" in res["status"]
    assert res["disabled"] is True


@pytest.mark.parametrize("status, detail", [
    (404, 'Could not find a US-listed company called "Zzyzx".'),
    (404, "Acme plc has no 10-K on SEC EDGAR. Foreign companies file a 20-F, which this app can't read yet."),
    (502, "SEC EDGAR is unavailable right now"),
])
def test_error_detail_shows_under_the_box(page, tmp_path, status, detail):
    res = run_search(page, tmp_path, status, {"detail": detail})
    assert detail in res["status"] and "text-rose-400" in res["statusClass"], res
    assert res["sockets"] == [] and res["disabled"] is False


def test_blank_input_sends_nothing(page, tmp_path):
    res = run_search(page, tmp_path, 200, STARTED, company="   ")
    assert res["calls"] == []


def test_second_click_while_in_flight_sends_nothing(page, tmp_path):
    scenario = """
await __h.flush();
__h.byId('tickerInput').value = 'Nvidia';
__h.setFetch(() => new Promise(() => {}));
searchCompany(); searchCompany(); await __h.flush();
""" + STATE
    res = run_page(page, scenario, tmp_path, localStorage={"api_key": KEY}, routes={"/api/metrics": [200, []]})
    assert len(res["calls"]) == 1 and res["disabled"] is True
