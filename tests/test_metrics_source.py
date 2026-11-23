from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import app

DB_ROW = {"id": 7, "company": "Apple", "year": "2024", "revenue": "391035"}


def _offline():
    raise ConnectionError("database down")


@pytest.mark.parametrize("get_metrics, expected_source", [
    (_offline, "sample"),
    (lambda: [], "sample"),
    (lambda: [dict(DB_ROW)], "database"),
], ids=["db-down", "db-empty", "db-rows"])
def test_metrics_say_whether_they_are_sample_or_database_data(monkeypatch, get_metrics, expected_source):
    monkeypatch.setattr("backend.database.metrics.get_metrics", get_metrics)
    client = TestClient(app)

    metrics = client.get("/api/metrics").json()
    assert isinstance(metrics, list) and metrics
    assert {row["source"] for row in metrics} == {expected_source}

    assert client.get("/").context["metrics_source"] == expected_source


@pytest.fixture
def rag_prompt(monkeypatch):
    """Asks a RAG question with no filing excerpts and returns the prompt the LLM received."""
    prompts = []

    def complete(prompt, **kwargs):
        prompts.append(prompt)
        return {"text": "ok", "provider": "gemini:test", "degraded_reason": None}
    monkeypatch.setattr("backend.routes.chat.get_llm_client", lambda: SimpleNamespace(complete=complete))
    monkeypatch.setattr("backend.routes.chat.vector_store.similarity_search", lambda **kwargs: [])

    def ask(get_metrics):
        monkeypatch.setattr("backend.database.metrics.get_metrics", get_metrics)
        TestClient(app).post("/api/chat", json={"question": "How is Apple doing?", "mode": "rag"})
        return prompts[-1]
    return ask


def test_rag_prompt_labels_sample_metrics_as_sample(rag_prompt):
    prompt = rag_prompt(_offline)
    assert "Audited" not in prompt
    assert "Sample data, not from your filings: Apple" in prompt


def test_rag_prompt_labels_stored_metrics_as_extracted_from_uploads(rag_prompt):
    prompt = rag_prompt(lambda: [dict(DB_ROW)])
    assert "Audited" not in prompt
    assert "Extracted from an uploaded 10-K: Apple" in prompt


def test_offline_summary_of_sample_metrics_is_labelled_sample(monkeypatch):
    def llm_down():
        raise RuntimeError("503 UNAVAILABLE")
    monkeypatch.setattr("backend.routes.chat.get_llm_client", llm_down)
    monkeypatch.setattr("backend.routes.chat.vector_store.similarity_search", lambda **kwargs: [])
    monkeypatch.setattr("backend.database.metrics.get_metrics", _offline)

    answer = TestClient(app).post("/api/chat", json={"question": "Summarize risks", "company": "Tesla",
                                                     "mode": "rag"}).json()["answer"]
    assert "Audited" not in answer
    assert "Sample data, not from your filings" in answer
