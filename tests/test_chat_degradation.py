"""Every /api/chat response says which path and provider answered, and flags a degraded answer
instead of passing off an error, a refusal or an empty string as the analyst's answer."""
import pytest
from fastapi.testclient import TestClient
from google.genai import types

import backend.app as backend_app
import backend.database.metrics as metrics_mod
from backend.app import app
from backend.config.settings import get_settings
from backend.llm.bedrock_client import bedrock_client
from backend.llm.gemini_client import gemini_client
from backend.vectorstore.pgvector_store import vector_store
from llm_fakes import FakeConverse, converse_response, failing_gemini, fake_gemini

client = TestClient(app)
RESPONSE_KEYS = {"answer", "response", "sources", "agentic", "mode", "provider", "degraded", "degraded_reason"}
CHUNK = {"content": "Q3 revenue was $94.9B.", "company": "Apple", "year": "2024", "chunk_index": 0, "distance": 0.1}


@pytest.fixture
def chunks(monkeypatch):
    def install(rows):
        monkeypatch.setattr(vector_store, "similarity_search", lambda **kwargs: rows)
    return install


@pytest.fixture
def bedrock(monkeypatch):
    monkeypatch.setattr(get_settings(), "LLM_PROVIDER", "bedrock")
    monkeypatch.setattr(bedrock_client, "_client", None)

    def install(fake):
        monkeypatch.setattr(bedrock_client, "_client", fake)
    return install


@pytest.fixture
def gemini(monkeypatch):
    def install(fake):
        monkeypatch.setattr(gemini_client, "_client", fake)
    return install


def ask(**body):
    res = client.post("/api/chat", json=body)
    assert res.status_code == 200, res.json()
    data = res.json()
    assert set(data) == RESPONSE_KEYS, sorted(data)
    assert data["response"] == data["answer"]
    return data


def rag(question="What is the revenue for Q3?", **body):
    data = ask(question=question, mode="rag", **body)
    assert data["mode"] == "rag" and data["agentic"] is False
    return data


def test_grounded_rag_answer_is_not_degraded(chunks, gemini):
    chunks([CHUNK])
    gemini(fake_gemini("Q3 revenue was $94.9B."))
    data = rag()
    assert data["answer"] == "Q3 revenue was $94.9B."
    assert (data["provider"], data["degraded"], data["degraded_reason"]) == (
        f"gemini:{get_settings().GEMINI_MODEL_ID}", False, None)


def test_rag_llm_failure_is_flagged_not_answered(chunks, gemini):
    chunks([CHUNK])
    gemini(failing_gemini(RuntimeError("503 UNAVAILABLE")))
    data = rag()
    assert (data["answer"], data["degraded"], data["degraded_reason"]) == (None, True, "llm_unavailable")


def test_rag_llm_failure_summarizes_stored_metrics_for_the_requested_company_only(monkeypatch, chunks, gemini):
    monkeypatch.setattr(backend_app, "fetch_metrics", lambda: [
        {"company": "Apple", "year": "2024", "revenue": "$391.04B", "source": "database"},
        {"company": "Tesla", "year": "2023", "revenue": "$96.77B", "source": "database"}])
    chunks([CHUNK])
    gemini(failing_gemini(RuntimeError("503 UNAVAILABLE")))
    data = rag(company="TSLA")
    assert data["answer"].startswith("### Financial Summary: Tesla"), data["answer"]
    assert (data["provider"], data["degraded_reason"]) == ("template_fallback", "llm_unavailable")


def test_rag_empty_llm_text_is_flagged(chunks, gemini):
    chunks([CHUNK])
    gemini(fake_gemini(None))
    data = rag()
    assert (data["answer"], data["degraded"], data["degraded_reason"]) == (None, True, "empty_answer")


def test_rag_gemini_truncated_answer_is_flagged(chunks, gemini):
    chunks([CHUNK])
    gemini(fake_gemini("Revenue grew because", types.FinishReason.MAX_TOKENS))
    data = rag()
    assert (data["answer"], data["degraded_reason"]) == ("Revenue grew because", "llm_truncated")


def test_rag_bedrock_truncated_answer_is_flagged(chunks, bedrock):
    chunks([CHUNK])
    bedrock(FakeConverse(converse_response("max_tokens", {"text": "Revenue grew because"})))
    data = rag()
    assert data["provider"] == f"bedrock:{get_settings().BEDROCK_TEXT_MODEL_ID}"
    assert (data["answer"], data["degraded"], data["degraded_reason"]) == ("Revenue grew because", True, "llm_truncated")


def test_rag_bedrock_guardrail_text_is_not_the_answer(chunks, bedrock):
    chunks([CHUNK])
    bedrock(FakeConverse(converse_response("guardrail_intervened", {"text": "Sorry, the model cannot answer this question."})))
    data = rag()
    assert (data["answer"], data["degraded"], data["degraded_reason"]) == (None, True, "guardrail")


def test_rag_gemini_safety_block_text_is_not_the_answer(chunks, gemini):
    chunks([CHUNK])
    gemini(fake_gemini("Sorry, the model cannot answer this question.", types.FinishReason.SAFETY))
    data = rag()
    assert (data["answer"], data["degraded"], data["degraded_reason"]) == (None, True, "guardrail")


def test_rag_answer_without_filing_excerpts_is_flagged(chunks, gemini):
    chunks([])
    gemini(fake_gemini("Revenue was $96.77B."))
    assert rag()["degraded_reason"] == "no_context"


def test_rag_with_vector_store_down_is_flagged(monkeypatch, gemini):
    monkeypatch.setattr(vector_store, "_get_engine", lambda: None)
    gemini(fake_gemini("Revenue was $96.77B."))
    assert rag()["degraded_reason"] == "vector_search_unavailable"


def test_agent_template_fallback_is_flagged(fake_market_data):
    data = ask(question="Give me a report on Apple")
    assert data["mode"] == "agent" and data["agentic"] is True
    assert "$123.45" in data["answer"]
    assert (data["provider"], data["degraded"], data["degraded_reason"]) == ("template_fallback", True, "llm_unavailable")


def test_agent_llm_answer_is_not_degraded(fake_market_data, gemini):
    gemini(fake_gemini("Apple report"))
    data = ask(question="Give me a report on Apple")
    assert (data["answer"], data["provider"], data["degraded"]) == (
        "Apple report", f"gemini:{get_settings().GEMINI_MODEL_ID}", False)


def test_agent_sources_do_not_leak_database_errors(monkeypatch, fake_market_data):
    def broken_db():
        raise RuntimeError('psycopg2.OperationalError: connection to server at "10.1.2.3" failed: password=hunter2')
    monkeypatch.setattr(metrics_mod, "get_metrics", broken_db)
    text = str(client.post("/api/chat", json={"question": "Give me a report on Apple"}).json()["sources"])
    assert "10.1.2.3" not in text and "hunter2" not in text, text


class RecordingEngine:
    def __init__(self):
        self.executed = []

    def connect(self):
        engine = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, statement, params):
                engine.executed.append((str(statement), params))
                return []
        return Conn()


def test_similarity_text_fallback_keeps_the_year_filter(monkeypatch):
    # No Gemini key, so the embedding fails and the text fallback runs.
    engine = RecordingEngine()
    monkeypatch.setattr(vector_store, "_get_engine", lambda: engine)
    vector_store.similarity_search(query="revenue", company="Apple", year="2023", k=4)
    sql, params = engine.executed[-1]
    assert "2023" in params.values(), (sql, params)
