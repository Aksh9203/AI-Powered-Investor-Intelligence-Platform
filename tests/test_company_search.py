"""POST /api/ingest/company: a company name becomes its newest 10-K from SEC EDGAR, ingested like an upload.

SEC EDGAR is faked at the tool boundary (ticker_tool and sec_edgar_tool); nothing leaves the process.
"""
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.tools.sec_edgar_tool import sec_edgar_tool
from backend.tools.ticker_tool import ticker_tool
from backend.vectorstore.pgvector_store import vector_store
from ingestion_support import dynamo, fake_aws, fake_llm, stored, task_store  # noqa: F401
from test_aws_mode import aws_mode  # noqa: F401

APPLE = {"success": True, "company": "Apple Inc.", "ticker": "AAPL", "cik": "0000320193"}
FILING = {"form": "10-K", "year": "2024", "report_date": "2024-09-28", "url": "https://www.sec.gov/Archives/aapl-20240928.htm"}
FILING_HTML = (b"<html><body><p>Apple Inc. Annual Report on Form 10-K for fiscal 2024.</p>"
               b"<p>Total net sales 391,035</p></body></html>")


@pytest.fixture
def sec(monkeypatch):
    """Canned SEC EDGAR answers for Apple; tests change the fields they need. `calls` records each SEC call."""
    state = {"resolve": APPLE, "tickers": {"0": {}}, "filings": {"success": True, "count": 1, "filings": [FILING],
             "company": "Apple Inc.", "ticker": "AAPL"}, "content": FILING_HTML, "saved": [], "chunks": {}, "calls": []}

    def record(name, value):
        state["calls"].append(name)
        return value

    monkeypatch.setattr(ticker_tool, "resolve", lambda q: record("resolve", state["resolve"]))
    monkeypatch.setattr(ticker_tool, "_fetch_sec_tickers", lambda: record("tickers", state["tickers"]))
    monkeypatch.setattr(sec_edgar_tool, "fetch_recent_10k_filings",
                        lambda c, limit_years=5: record("filings", state["filings"]))
    monkeypatch.setattr(sec_edgar_tool, "download_filing_content", lambda url: record("download", state["content"]))
    monkeypatch.setattr("backend.database.metrics.get_metrics", lambda: state["saved"])
    monkeypatch.setattr(vector_store, "label_for", lambda name: state["chunks"].get(name))
    return state


def search(company):
    return TestClient(app).post("/api/ingest/company", json={"company": company})


@pytest.mark.parametrize("company", ["   ", "x" * 101])
def test_blank_or_long_input_is_rejected(sec, task_store, company):
    res = search(company)
    assert res.status_code == 400, res.text
    assert sec["calls"] == []


def test_unknown_company_is_404(sec, task_store):
    sec["resolve"] = {"success": False, "cik": None, "company": "Zzyzx", "ticker": "ZZYZX"}
    res = search("Zzyzx")
    assert res.status_code == 404
    assert res.json()["detail"] == 'Could not find a US-listed company called "Zzyzx".'


def test_sec_ticker_list_down_is_502(sec, task_store):
    sec["resolve"] = {"success": False, "cik": None, "company": "Costco", "ticker": "COSTCO"}
    sec["tickers"] = None
    res = search("Costco")
    assert res.status_code == 502
    assert "SEC EDGAR is unavailable" in res.json()["detail"]


def test_company_without_10k_is_404_with_20f_hint(sec, task_store):
    sec["filings"] = {"success": True, "count": 0, "filings": [], "company": "Apple Inc.", "ticker": "AAPL"}
    res = search("Apple")
    assert res.status_code == 404
    assert res.json()["detail"] == ("Apple Inc. has no 10-K on SEC EDGAR. Foreign companies file a 20-F, "
                                    "which this app can't read yet.")


def test_edgar_error_is_502(sec, task_store):
    sec["filings"] = {"success": False, "error": "SEC EDGAR returned status 503", "filings": []}
    res = search("Apple")
    assert res.status_code == 502
    assert res.json()["detail"] == "SEC EDGAR is unavailable right now (SEC EDGAR returned status 503)"


def test_saved_company_and_year_returns_exists_without_download(sec, task_store, fake_llm):
    llm = fake_llm()
    sec["saved"] = [{"company": "Apple Inc.", "year": "FY2023"}, {"company": "Apple Inc.", "year": "2024"}]  # year is VARCHAR
    res = search("apple")
    assert res.status_code == 200, res.text
    assert res.json() == {"status": "exists", "company": "Apple Inc.", "year": 2024}
    assert "download" not in sec["calls"] and task_store.rows == {} and llm.generate_calls == 0


def test_a_different_saved_year_still_ingests(sec, task_store, fake_aws, fake_llm, stored):
    fake_llm()
    sec["saved"] = [{"company": "Apple Inc.", "year": "2023"}]
    assert search("Apple").json()["status"] == "started"


def test_a_saved_filing_labelled_with_another_fiscal_year_returns_exists(sec, task_store, fake_llm):
    # Retailers name a fiscal year by when it starts: the 10-K for the year ending February 2025 says "fiscal 2024",
    # so EDGAR's report-date year (2025) never matches the year Gemini saved (2024).
    llm = fake_llm()
    sec["filings"]["filings"] = [{**FILING, "year": "2025", "report_date": "2025-02-01"}]
    sec["saved"] = [{"company": "Apple Inc.", "year": "2024"}]
    sec["chunks"] = {"AAPL_2025_10k.htm": ("Apple Inc.", "2024")}
    res = search("Apple")
    assert res.json() == {"status": "exists", "company": "Apple Inc.", "year": 2024}
    assert "download" not in sec["calls"] and task_store.rows == {} and llm.generate_calls == 0


def test_a_saved_filing_whose_metrics_are_missing_is_ingested_again(sec, task_store, fake_aws, fake_llm, stored):
    fake_llm()
    sec["chunks"] = {"AAPL_2024_10k.htm": ("Apple Inc.", "2024")}  # its metrics row never saved
    assert search("Apple").json()["status"] == "started"


def test_download_failure_is_502(sec, task_store):
    sec["content"] = None
    res = search("Apple")
    assert res.status_code == 502
    assert res.json()["detail"] == "Could not download the 10-K from SEC EDGAR."
    assert task_store.rows == {}


def test_local_search_ingests_the_filing(sec, task_store, fake_aws, fake_llm, stored):
    fake_llm()
    res = search("Apple")
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["status"], body["mode"], body["company"], body["year"]) == ("started", "local", "Apple Inc.", 2024)
    assert body["file_name"] == "AAPL_2024_10k.htm" and body["websocket_url"] == f"/ws/ingestion/{body['task_id']}"
    task = task_store.get_task(body["task_id"])
    assert task["status"] == "completed", task
    assert any("Total net sales" in c["content"] for c in stored["chunks"])


def test_aws_search_uploads_html_and_starts_the_run(sec, aws_mode):
    s3, sfn, dynamo, local_runs = aws_mode
    dynamo.stub.add_response("put_item", {})
    dynamo.stub.add_response("update_item", {})
    res = search("Apple")
    assert res.status_code == 200, res.text
    assert res.json()["mode"] == "aws" and local_runs == []
    (put,) = s3.calls
    assert put["ContentType"] == "text/html" and put["Key"].endswith("/AAPL_2024_10k.htm")
    assert len(sfn.calls) == 1
