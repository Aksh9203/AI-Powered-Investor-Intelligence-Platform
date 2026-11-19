"""The dashboard's numbers come from GET /api/metrics, labelled by source, with nothing made up."""
import re

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from dashboard_page import needs_node, run_page

pytestmark = needs_node
KEY = "s3cret"


def db_row(company, year, revenue, **fields):
    """A financial_metrics row as backend.database.metrics.get_metrics returns it."""
    row = {"id": 1, "company": company, "year": year, "revenue": revenue, "net_income": "2000000000",
           "operating_income": "3000000000", "cash_flow": "2500000000", "total_assets": "40000000000",
           "total_liabilities": "10000000000", "risk_factors": ["Supply risk"], "growth_drivers": ["New plant"],
           "created_at": "2025-02-01T00:00:00", "rn": 1}
    return {**row, **fields}


ZYXEL_2024 = db_row("Zyxel Holdings", "2024", "12340000000", net_income=None)
ZYXEL_2023 = db_row("Zyxel Holdings", "2023", "10000000000")


@pytest.fixture
def api(monkeypatch):
    """GET /api/metrics as the real backend serves it for the given database rows ([] means sample data)."""
    def metrics(rows):
        monkeypatch.setattr("backend.database.metrics.get_metrics", lambda: rows)
        return TestClient(app).get("/api/metrics").json()
    return metrics


@pytest.fixture
def page(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr("backend.database.metrics.get_metrics", lambda: [])
        return TestClient(app).get("/").text


STATE = """
await __h.flush();
const t = __h.text;
return {badge: t('activeCompanyBadge'), source: t('dataSourceBadge'), revenue: t('kpiRevenue'), net: t('kpiNetIncome'),
        netMargin: t('kpiNetMargin'), yoy: t('kpiYoY'), years: __h.byId('yearPills').children.map(c => c.textContent.trim()),
        pills: t('tickerPills'), pageText: __h.pageText(),
        metricsCalls: __h.fetchCalls.filter(c => c.url === '/api/metrics').map(c => c.opts.headers || {})};
"""


def run_data(page, tmp_path, status, body, scenario=""):
    return run_page(page, scenario + STATE, tmp_path, localStorage={"api_key": KEY},
                    routes={"/api/metrics": [status, body]})


def test_kpis_come_from_api_metrics(page, api, tmp_path):
    res = run_data(page, tmp_path, 200, api([ZYXEL_2024]))
    assert res["metricsCalls"] == [{"X-API-Key": KEY}]
    assert "Zyxel Holdings" in res["badge"] and "FY2024" in res["badge"], res["badge"]
    assert res["revenue"] == "$12.34B"


def test_missing_metric_shows_na_not_zero(page, api, tmp_path):
    res = run_data(page, tmp_path, 200, api([ZYXEL_2024]))
    assert res["net"] == "n/a" and "n/a" in res["netMargin"], res
    assert "$0" not in res["net"]


def test_every_fiscal_year_the_api_returns_is_selectable(page, api, tmp_path):
    rows = api([ZYXEL_2024, ZYXEL_2023])
    latest = run_data(page, tmp_path, 200, rows)
    assert latest["years"] == ["FY2023", "FY2024"]
    assert (latest["revenue"], latest["yoy"]) == ("$12.34B", "+23.4% YoY")
    older = run_data(page, tmp_path, 200, rows, "await __h.flush(); selectFiscalYear('2023');")
    assert older["revenue"] == "$10.00B" and "FY2023" in older["badge"]


def test_sample_rows_are_labelled_as_sample(page, api, tmp_path):
    sample = run_data(page, tmp_path, 200, api([]))
    assert "Sample data, not from your filings" in sample["source"], sample["source"]
    real = run_data(page, tmp_path, 200, api([ZYXEL_2024]))
    assert "Sample" not in real["source"] and real["source"], real["source"]


def test_no_data_shows_an_empty_state(page, tmp_path):
    res = run_data(page, tmp_path, 200, [])
    assert "No financial data yet" in res["badge"], res["badge"]
    assert res["revenue"] in ("n/a", "—")


def test_metrics_error_is_shown(page, tmp_path):
    res = run_data(page, tmp_path, 401, {"detail": "Unauthorized: Missing or invalid 'X-API-Key' header."})
    assert "HTTP 401" in res["badge"], res["badge"]


def test_page_has_no_made_up_numbers(page, api, tmp_path):
    assert "Math.random" not in page
    for fabricated in ["Confidence:", "ACCESSION", "Accession", "0000789019", "$242.80", "Audited"]:
        assert fabricated not in page, fabricated
    res = run_data(page, tmp_path, 200, api([]))
    assert not re.search(r"Confidence|CIK|ACCESSION|Audited|audited", res["pageText"]), res["pageText"][:500]


def test_ticker_without_data_shows_no_numbers(page, api, tmp_path):
    res = run_data(page, tmp_path, 200, api([ZYXEL_2024]), """
await __h.flush();
__h.byId('tickerInput').value = 'NVDA';
runAgenticInquiry(); await __h.flush();
""")
    assert "Zyxel Holdings" in res["badge"] and res["revenue"] == "$12.34B", res


def test_risk_factors_show_as_text(page, api, tmp_path):
    rows = api([db_row("Zyxel Holdings", "2024", "1", risk_factors=["Risk <b>x</b>"])])
    res = run_page(page, "await __h.flush(); switchTab('risks'); return __h.byId('catalystDeck').innerHTML;", tmp_path,
                   localStorage={"api_key": KEY}, routes={"/api/metrics": [200, rows]})
    assert "Risk &lt;b&gt;x&lt;/b&gt;" in res and "<b>x</b>" not in res, res


def test_benchmark_compares_the_companies_the_api_returns(page, api, tmp_path):
    rows = api([ZYXEL_2024, db_row("Acme Robotics", "2024", "5000000000")])
    res = run_page(page, "await __h.flush(); setMode('benchmark'); return {table: __h.text('benchmarkTableBody'),"
                         " count: __h.text('benchmarkCountBadge')};", tmp_path,
                   localStorage={"api_key": KEY}, routes={"/api/metrics": [200, rows]})
    assert "Zyxel Holdings" in res["table"] and "Acme Robotics" in res["table"], res
    assert "$12.34B" in res["table"] and "$5.00B" in res["table"]
    assert res["count"] == "COMPARING 2 PEERS"


def test_item7_ask_alex_survives_apostrophes(page, api, tmp_path):
    rows = api([db_row("O'Reilly Media", "2024", "1000000000")])
    asked = run_page(page, """
await __h.flush(); switchTab('sec_items');
const item7 = __h.byId('secItemsContainer').children.find(card => card.textContent.includes('Item 7'));
item7.lastChild.lastChild.click(); await __h.flush();
return __h.fetchCalls.filter(c => c.url === '/api/chat').map(c => JSON.parse(c.opts.body).question);
""", tmp_path, localStorage={"api_key": KEY}, routes={"/api/metrics": [200, rows]})
    assert len(asked) == 1, asked
    assert "Item 7: Management's Discussion & Analysis" in asked[0] and "O'Reilly Media" in asked[0], asked
