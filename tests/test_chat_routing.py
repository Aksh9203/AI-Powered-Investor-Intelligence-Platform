"""/api/chat routes to the agent or RAG the way the user asked."""
import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agents.research_agent import research_agent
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


def test_a_slow_chat_does_not_hold_up_other_requests(monkeypatch):
    def slow_run(question):
        time.sleep(1.0)  # stands in for the agent's blocking Gemini and SEC calls
        return {"answer": "x", "tools_used": [], "provider": "p", "degraded_reason": None}
    monkeypatch.setattr(research_agent, "run", slow_run)

    async def main():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            started = time.perf_counter()

            async def health():
                await asyncio.sleep(0.1)  # let the chat request start first
                assert (await c.get("/health")).status_code == 200
                return time.perf_counter() - started
            return await asyncio.gather(c.post("/api/chat", json={"question": "hi", "mode": "agent"}), health())
    chat, health_done = asyncio.run(main())
    assert chat.status_code == 200
    assert health_done < 0.6, f"/health finished {health_done:.2f}s in, behind the 1s chat"
