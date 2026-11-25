"""The research agent never reports an empty or abandoned LLM run as a successful answer."""
import boto3
import pytest
from botocore.stub import Stubber

import backend.database.metrics as metrics_mod
from backend.agents.research_agent import research_agent
from backend.config.settings import get_settings
from backend.llm.bedrock_client import bedrock_client
from backend.llm.gemini_client import gemini_client
from llm_fakes import FakeConverse, ScriptedGemini, converse_response, fake_gemini, function_call, gemini_reply, tool_use


@pytest.fixture
def bedrock(monkeypatch):
    monkeypatch.setattr(get_settings(), "LLM_PROVIDER", "bedrock")

    def install(fake):
        monkeypatch.setattr(bedrock_client, "_client", fake)
        return fake
    return install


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


@pytest.mark.parametrize("stop", ["max_tokens", "guardrail_intervened", "content_filtered"])
def test_bedrock_terminal_stop_reasons_end_the_loop(bedrock, fake_market_data, stop):
    fake = bedrock(FakeConverse(converse_response(stop)))
    out = research_agent.run("Give me a report on Apple")
    assert fake.calls == 1, f"looped {fake.calls} times on stopReason={stop}"
    assert_not_empty_success(out)


@pytest.mark.parametrize("text", [None, ""])
def test_gemini_empty_text_is_not_success(monkeypatch, text):
    monkeypatch.setattr(gemini_client, "_client", fake_gemini(text))
    assert_not_empty_success(research_agent.run("Give me a report on Apple"))


def test_bedrock_running_out_of_turns_is_not_empty_success(bedrock, fake_market_data):
    bedrock(FakeConverse(converse_response("tool_use", tool_use("lookup_company_ticker", {"company_name": "Apple"}))))
    assert_not_empty_success(research_agent.run("Give me a report on Apple"))


def test_bad_tool_argument_goes_back_to_the_model(bedrock, fake_market_data):
    fake = bedrock(FakeConverse(
        converse_response("tool_use", tool_use("fetch_sec_10k_filings", {"ticker_or_company": "AAPL", "limit_years": "five"})),
        converse_response("end_turn", {"text": "Apple report"})))
    out = research_agent.run("Give me a report on Apple")
    assert fake.calls == 2 and out.get("mode") != "deterministic_fallback", (fake.calls, out.get("mode"))
    assert out["answer"] == "Apple report"


def test_fallback_reuses_tool_results_from_the_failed_llm_run(bedrock, fake_market_data, tool_calls):
    bedrock(FakeConverse(converse_response("tool_use", tool_use("lookup_company_ticker", {"company_name": "Apple"})),
                         RuntimeError("ThrottlingException")))
    research_agent.run("Give me a report on Apple")
    assert tool_calls.count("lookup_company_ticker") == 1, tool_calls


def test_bedrock_sends_stored_metrics_back_to_the_model(bedrock, monkeypatch, fake_market_data):
    # A real botocore client behind Stubber validates and serializes the tool result locally; nothing is sent.
    monkeypatch.setattr(metrics_mod, "get_metrics", lambda: [
        {"company": "Apple", "year": 2024, "revenue": "391035", "created_at": "2025-01-01T12:00:00"}])
    real = boto3.client("bedrock-runtime", region_name="us-east-1")
    stub = Stubber(real)
    stub.add_response("converse", converse_response("tool_use", tool_use("query_processed_metrics", {"company": "Apple"})))
    stub.add_response("converse", converse_response("end_turn", {"text": "Apple revenue was $391,035M."}))
    stub.activate()
    bedrock(real)
    out = research_agent.run("Give me a report on Apple")
    assert out["answer"] == "Apple revenue was $391,035M.", out
    stub.assert_no_pending_responses()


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
