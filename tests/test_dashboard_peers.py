"""Adding a ticker, exporting CSV and finishing an upload all act on the data the backend actually has."""
import json
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from dashboard_page import needs_node, run_page
from test_dashboard_data import KEY, ZYXEL_2023, ZYXEL_2024, api, db_row, page  # noqa: F401

SAMPLE_TICKERS = {"Tesla": "TSLA", "Apple": "AAPL", "Microsoft": "MSFT", "Alphabet": "GOOGL"}


def test_metrics_rows_carry_known_tickers(api):
    assert {r["company"]: r["ticker"] for r in api([])} == SAMPLE_TICKERS
    assert api([ZYXEL_2024])[0]["ticker"] == ""


def run_peers(page, tmp_path, rows, scenario, prompts=()):
    return run_page(page, "await __h.flush();" + scenario, tmp_path, localStorage={"api_key": KEY},
                    routes={"/api/metrics": [200, rows]}, prompts=list(prompts))


BENCHMARK = "return {count: __h.text('benchmarkCountBadge'), table: __h.text('benchmarkTableBody'), alerts: __h.alerts};"


@needs_node
def test_adding_a_ticker_with_data_joins_the_comparison(page, api, tmp_path):
    res = run_peers(page, tmp_path, api([]), "setMode('benchmark'); toggleBenchmarkPeer('Tesla'); promptAddTicker();" + BENCHMARK,
                    prompts=["tsla"])
    assert res["count"] == "COMPARING 4 PEERS" and "Tesla" in res["table"], res
    assert res["alerts"] == []


@needs_node
def test_adding_a_ticker_without_data_says_how_to_get_it(page, api, tmp_path):
    res = run_peers(page, tmp_path, api([]), "setMode('benchmark'); promptAddTicker();" + BENCHMARK, prompts=["NVDA"])
    assert res["alerts"] == ["No data for NVDA yet. Upload its 10-K or ask the agent."]
    assert res["count"] == "COMPARING 4 PEERS" and "NVDA" not in res["table"]


@needs_node
def test_csv_export_uses_the_selected_year(page, api, tmp_path):
    res = run_peers(page, tmp_path, api([ZYXEL_2024, ZYXEL_2023]), """
selectFiscalYear('2023'); exportCSV();
const link = __h.clicks[__h.clicks.length - 1];
return {file: link.getAttribute('download'), href: link.getAttribute('href'), shown: __h.text('kpiRevenue')};
""")
    csv = unquote(res["href"].split(",", 1)[1])
    assert res["shown"] == "$10.00B" and "FY2023" in res["file"], res
    assert '"revenue","10000000000"' in csv and "12340000000" not in csv, csv


@needs_node
def test_completed_upload_refreshes_the_data_view(page, api, tmp_path):
    before = api([ZYXEL_2024])
    after = api([ZYXEL_2024, db_row("Acme Robotics", "2025", "5000000000")])
    upload = {"task_id": "t1", "file_name": "acme-2025-10k.pdf", "s3_uri": "file://x", "websocket_url": "/ws/ingestion/t1",
              "mode": "local"}
    done = {"task_id": "t1", "filename": "acme-2025-10k.pdf", "status": "completed", "progress": 100,
            "message": "Document ingestion and KPI extraction completed successfully!",
            "data": {"company": "Acme Robotics", "year": "2025"}, "mode": "local", "execution_arn": None,
            "updated_at": "2026-11-18T00:00:00+00:00"}
    res = run_peers(page, tmp_path, before, f"""
const shownBefore = __h.text('activeCompanyBadge');
__h.setFetch(url => __h.respond(200, url === '/api/upload' ? {json.dumps(upload)} : {json.dumps(after)}));
const fi = __h.byId('modalFileInput'); fi.files = [{{name: 'acme-2025-10k.pdf', size: 10}}];
openUploadModal(); handleFileSelected({{target: fi}});
await uploadSelectedFile();
const ws = __h.sockets[0]; __h.wsOpen(ws); __h.wsSend(ws, {json.dumps(done)}); __h.wsClose(ws, 1000);
await __h.flush();
return {{shownBefore, shownAfter: __h.text('activeCompanyBadge'), revenue: __h.text('kpiRevenue'),
         metricsLoads: __h.fetchCalls.filter(c => c.url === '/api/metrics').length}};
""")
    assert "Zyxel Holdings" in res["shownBefore"]
    assert res["metricsLoads"] == 2
    assert "Acme Robotics" in res["shownAfter"] and "FY2025" in res["shownAfter"] and res["revenue"] == "$5.00B", res
