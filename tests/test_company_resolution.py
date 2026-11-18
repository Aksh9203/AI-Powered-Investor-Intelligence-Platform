"""Company names and tickers resolve to the company the user meant, or say they could not."""
import pytest

import backend.database.metrics as metrics_mod
from backend.agents.research_agent import research_agent
from backend.tools.ticker_tool import ticker_tool

SEC_SAMPLE = {
    "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
    "1": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
    "2": {"cik_str": 37996, "ticker": "F", "title": "FORD MOTOR CO"},
}


@pytest.fixture
def sec_tickers(monkeypatch):
    monkeypatch.setattr(ticker_tool, "_fetch_sec_tickers", lambda: SEC_SAMPLE)


def test_shared_first_word_does_not_hijack_another_company(sec_tickers):
    res = ticker_tool.resolve("Apple Hospitality REIT")
    assert res["ticker"] != "AAPL", res


def test_exact_ticker_beats_title_substring(sec_tickers):
    res = ticker_tool.resolve("F")
    assert res["ticker"] == "F", res


@pytest.mark.parametrize("query", ["", "???"])
def test_empty_query_does_not_resolve(sec_tickers, query):
    res = ticker_tool.resolve(query)
    assert res["success"] is False, res


@pytest.mark.parametrize("query", ["Microsoft Corporation", "Ford Motor Company"])
def test_full_legal_name_resolves(sec_tickers, query):
    assert ticker_tool.resolve(query)["success"] is True


@pytest.mark.parametrize("query", ["MSFT", "Microsoft Corporation"])
def test_stored_metrics_found_by_ticker_or_full_name(monkeypatch, query):
    monkeypatch.setattr(metrics_mod, "get_metrics", lambda: [{"company": "Microsoft", "year": 2024},
                                                             {"company": "Apple", "year": 2024}])
    out = research_agent.execute_tool("query_processed_metrics", {"company": query})
    assert [m["company"] for m in out["metrics"]] == ["Microsoft"], out


def test_fallback_does_not_turn_the_last_word_into_a_company(sec_tickers, fake_market_data):
    out = research_agent.run("Give me a report on Coca-Cola please")
    first = out["answer"].splitlines()[0]
    assert "please" not in first.lower(), first


def test_fallback_says_when_it_could_not_resolve_a_company(sec_tickers, fake_market_data):
    out = research_agent.run("Give me a report on Coca-Cola")
    assert out["success"] is False, out["answer"]
    assert "Could not" in out["answer"], out["answer"]
