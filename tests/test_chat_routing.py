"""/api/chat routes to the agent or RAG the way the user asked."""
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.vectorstore.pgvector_store import vector_store

client = TestClient(app)


@pytest.fixture
def no_rag_db(monkeypatch):
    monkeypatch.setattr(vector_store, "similarity_search", lambda **kwargs: [])


def ask(**body):
    res = client.post("/api/chat", json=body)
    assert res.status_code == 200, res.json()
    return res.json()


@pytest.mark.parametrize("question", ["What drove revenue in the second quarter?",
                                      "Which sector had the best margins?"])
def test_auto_mode_ignores_trigger_words_inside_other_words(no_rag_db, question):
    assert ask(question=question)["agentic"] is False


def test_auto_mode_still_routes_report_requests_to_the_agent(fake_market_data):
    assert ask(question="Fetch the latest SEC filings for Apple")["agentic"] is True


def test_rag_mode_never_runs_the_agent(no_rag_db, fake_market_data):
    assert ask(question="Give me a report on Apple", mode="rag")["agentic"] is False


def test_agent_mode_always_runs_the_agent(fake_market_data):
    assert ask(question="What is Apple's revenue?", mode="agent")["agentic"] is True


def test_unknown_mode_is_rejected():
    assert client.post("/api/chat", json={"question": "hi", "mode": "turbo"}).status_code == 422
