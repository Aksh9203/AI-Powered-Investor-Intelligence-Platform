"""The research agent never reports an empty or abandoned LLM run as a successful answer."""
import pytest

import backend.database.metrics as metrics_mod
from backend.agents.research_agent import research_agent
from backend.llm.gemini_client import gemini_client
from llm_fakes import ScriptedGemini, fake_gemini, function_call, gemini_reply


@pytest.fixture
def gemini(monkeypatch):
    def install(*replies):
        fake = ScriptedGemini(*replies)
        monkeypatch.setattr(gemini_client, "_client", fake.client)
        return fake
    return install


@pytest.fixture
def tool_calls(monkeypatch):
    calls = []
    real = research_agent.execute_tool

    def spy(name, tool_input):
        calls.append(name)
        return real(name, tool_input)
    monkeypatch.setattr(research_agent, "execute_tool", spy)
    return calls


def assert_not_empty_success(out):
    assert not (out["success"] and out["answer"] == ""), out


@pytest.mark.parametrize("text", [None, ""])
def test_gemini_empty_text_is_not_success(monkeypatch, text):
    monkeypatch.setattr(gemini_client, "_client", fake_gemini(text))
    assert_not_empty_success(research_agent.run("Give me a report on Apple"))


@pytest.mark.parametrize("finish", ["MAX_TOKENS", "SAFETY", "PROHIBITED_CONTENT"])
def test_gemini_terminal_finish_reasons_end_the_run(gemini, fake_market_data, finish):
    fake = gemini({"candidates": [{"finishReason": finish}]})
    out = research_agent.run("Give me a report on Apple")
    assert len(fake.requests) == 1, f"sent {len(fake.requests)} requests on finishReason={finish}"
    assert_not_empty_success(out)


def test_gemini_running_out_of_function_calls_is_not_empty_success(gemini, fake_market_data):
    fake = gemini(gemini_reply(function_call("lookup_company_ticker", {"company_name": "Apple"})))
    out = research_agent.run("Give me a report on Apple")
    assert len(fake.requests) > 1
    assert_not_empty_success(out)


def test_gemini_bad_tool_argument_goes_back_to_the_model(gemini, fake_market_data):
    fake = gemini(gemini_reply(function_call("fetch_sec_10k_filings", {"ticker_or_company": "AAPL", "limit_years": "five"})),
                  gemini_reply({"text": "Apple report"}))
    out = research_agent.run("Give me a report on Apple")
    assert len(fake.requests) == 2 and out.get("mode") != "deterministic_fallback", (len(fake.requests), out.get("mode"))
    assert out["answer"] == "Apple report"
    assert "error" in fake.function_responses(1)[0]["response"], fake.function_responses(1)


def test_gemini_fallback_reuses_tool_results_from_the_failed_llm_run(gemini, fake_market_data, tool_calls):
    gemini(gemini_reply(function_call("lookup_company_ticker", {"company_name": "Apple"})), 400)
    out = research_agent.run("Give me a report on Apple")
    assert out["provider"] == "template_fallback", out
    assert tool_calls.count("lookup_company_ticker") == 1, tool_calls


def test_gemini_sends_stored_metrics_back_to_the_model(gemini, monkeypatch, fake_market_data):
    monkeypatch.setattr(metrics_mod, "get_metrics", lambda: [
        {"company": "Apple", "year": 2024, "revenue": "391035", "created_at": "2025-01-01T12:00:00"}])
    fake = gemini(gemini_reply(function_call("query_processed_metrics", {"company": "Apple"})),
                  gemini_reply({"text": "Apple revenue was $391,035M."}))
    out = research_agent.run("Give me a report on Apple")
    assert out["answer"] == "Apple revenue was $391,035M.", out
    [sent] = fake.function_responses(1)
    assert sent["response"]["result"]["metrics"][0]["revenue"] == "391035", sent
