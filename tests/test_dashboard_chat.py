"""The chat panel sends the owner's key and chosen mode, and shows answers, degraded answers and errors for what they are."""
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.agents.research_agent import research_agent
from backend.app import app
from backend.config.settings import get_settings
from backend.llm.gemini_client import gemini_client
from backend.vectorstore.pgvector_store import vector_store
from dashboard_page import needs_node, run_page
from llm_fakes import failing_gemini, fake_gemini

pytestmark = needs_node
KEY = "s3cret"
# Optional local copy of the marked build the page pins; CI has none, so those tests skip there.
MARKED = os.environ.get("MARKED_UMD_PATH")
IDENTITY_MARKED = "window.marked = {setOptions() {}, parse: s => s};"  # passes raw HTML through, as real marked does


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr("backend.database.metrics.get_metrics", lambda: [])
    monkeypatch.setattr(vector_store, "similarity_search", lambda **kwargs: [])
    return TestClient(app)


@pytest.fixture
def page(client):
    return client.get("/").text


def ask_scenario(status, body, question="What was operating margin?", setup=""):
    """Types a question, answers it with (status, body) and reports what the page shows."""
    return setup + f"""
__h.setFetch(() => __h.respond({status}, {json.dumps(body)}));
__h.byId('chatInput').value = {json.dumps(question)};
await sendChatMessage();
""" + STATE


STATE = """
const b = __h.bubbles(); const last = b[b.length - 1] || '';
return {bubble: last.replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ').trim(), html: last,
        status: __h.text('chatStatusText'), provider: __h.text('llmProviderBadge'),
        sent: __h.fetchCalls.filter(c => c.url === '/api/chat').map(c => ({url: c.url, body: JSON.parse(c.opts.body), headers: c.opts.headers})),
        traces: __h.traces(), sendDisabled: __h.byId('btnSendChat').disabled};
"""


def run_chat(page, scenario, tmp_path, **spec):
    return run_page(page, scenario, tmp_path, localStorage={"api_key": KEY}, **spec)


def degraded_rag_answer(client, monkeypatch):
    """A real RAG response: the LLM answers, but no filing excerpts were found."""
    monkeypatch.setattr(gemini_client, "_client", fake_gemini("Operating margin was 44%."))
    return client.post("/api/chat", json={"question": "What was operating margin?", "mode": "rag"}).json()


def test_chat_sends_the_key_and_the_chosen_mode(page, client, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "API_KEY", KEY)
    pick = "currentCompany = 'Zyxel Holdings';"
    sent = [run_chat(page, ask_scenario(200, {}, setup=pick + "toggleAgentMode();" * n), tmp_path)["sent"][0]
            for n in range(4)]
    assert [s["body"]["mode"] for s in sent] == ["auto", "agent", "rag", "auto"]
    assert sent[0]["body"]["company"] == "Zyxel Holdings"
    assert sent[0]["headers"]["X-API-Key"] == KEY
    for s in (sent[0], sent[2]):  # agent mode would reach the live agent tools
        assert client.post(s["url"], json=s["body"], headers=s["headers"]).status_code == 200


def test_mode_badge_names_the_mode_it_sends(page, tmp_path):
    labels = run_chat(page, "const l = [__h.text('agentModeText')];"
                            "for (let i = 0; i < 3; i++) { toggleAgentMode(); l.push(__h.text('agentModeText')); }"
                            "return l;", tmp_path)
    assert labels == ["Auto", "Agent", "RAG", "Auto"], labels


def test_one_question_at_a_time(page, tmp_path):
    scenario = """
__h.byId('chatInput').value = 'first'; sendChatMessage();
await __h.flush();
const disabledWhilePending = __h.byId('btnSendChat').disabled;
__h.byId('chatInput').value = 'second'; sendChatMessage();
await __h.flush();
return {requests: __h.fetchCalls.filter(c => c.url === '/api/chat').length, disabledWhilePending, kept: __h.byId('chatInput').value};
"""
    res = run_chat(page, scenario, tmp_path)
    assert res == {"requests": 1, "disabledWhilePending": True, "kept": "second"}


def test_send_button_comes_back_after_the_answer(page, client, monkeypatch, tmp_path):
    res = run_chat(page, ask_scenario(200, degraded_rag_answer(client, monkeypatch)), tmp_path)
    assert res["sendDisabled"] is False


@pytest.mark.parametrize("status, body, shown", [
    (500, {"detail": "boom"}, "HTTP 500: boom"),
    (401, {"detail": "Unauthorized: Missing or invalid 'X-API-Key' header."}, "HTTP 401"),
    (429, {"error": "Rate limit exceeded: 20 per 1 minute"}, "HTTP 429: Rate limit exceeded: 20 per 1 minute"),
], ids=["500", "401", "429"])
def test_http_errors_show_as_errors(page, tmp_path, status, body, shown):
    res = run_chat(page, ask_scenario(status, body), tmp_path)
    assert shown in res["bubble"], res["bubble"]
    assert "Audited" not in res["bubble"] and "Synthesis" not in res["bubble"]
    assert "chat-error" in res["html"]


def test_rate_limit_body_from_the_backend_is_shown(page, client, tmp_path):
    for _ in range(25):
        r = client.post("/api/chat", json={"question": ""})
        if r.status_code == 429:
            break
    res = run_chat(page, ask_scenario(429, r.json()), tmp_path)
    assert "HTTP 429: Rate limit exceeded" in res["bubble"], res["bubble"]


def test_network_failure_shows_as_an_error(page, tmp_path):
    scenario = ask_scenario(200, {}).replace("__h.setFetch(() => __h.respond(200, {}));",
                                             "__h.setFetch(() => Promise.reject(new TypeError('Failed to fetch')));")
    res = run_chat(page, scenario, tmp_path)
    assert "Failed to fetch" in res["bubble"] and "chat-error" in res["html"]
    assert "Audited" not in res["bubble"] and "Synthesis" not in res["bubble"]


def test_degraded_answer_carries_a_visible_warning(page, client, monkeypatch, tmp_path):
    data = degraded_rag_answer(client, monkeypatch)
    assert (data["degraded"], data["degraded_reason"]) == (True, "no_context")
    res = run_chat(page, ask_scenario(200, data), tmp_path)
    assert "Operating margin was 44%." in res["bubble"]
    assert "chat-degraded" in res["html"] and "no_context" in res["bubble"], res["html"]


def test_missing_answer_says_so(page, client, monkeypatch, tmp_path):
    monkeypatch.setattr(gemini_client, "_client", failing_gemini(RuntimeError("503 UNAVAILABLE")))
    data = client.post("/api/chat", json={"question": "What was operating margin?", "mode": "rag"}).json()
    assert data["answer"] is None
    res = run_chat(page, ask_scenario(200, data), tmp_path)
    assert "No answer" in res["bubble"] and "llm_unavailable" in res["bubble"], res["bubble"]
    assert "undefined" not in res["bubble"] and "null" not in res["bubble"]


def test_provider_badge_shows_who_answered(page, client, monkeypatch, tmp_path):
    before = run_chat(page, STATE, tmp_path)
    assert "Gemini" not in before["status"] + before["provider"]
    assert "Not connected yet" in before["status"] and "Not connected yet" in before["provider"]

    data = degraded_rag_answer(client, monkeypatch)
    after = run_chat(page, ask_scenario(200, data), tmp_path)
    assert data["provider"] in after["provider"] and data["provider"] in after["status"], after

    failed = run_chat(page, ask_scenario(500, {"detail": "LLM down"}), tmp_path)
    assert "Gemini" not in failed["status"] and "500" in failed["status"], failed["status"]


def test_agent_tools_come_from_sources(page, client, monkeypatch, tmp_path):
    monkeypatch.setattr(research_agent, "run", lambda prompt: {
        "answer": "Apple filed its 10-K.", "provider": "gemini:test", "degraded_reason": None,
        "tools_used": [{"tool": "fetch_sec_10k_filings", "input": {"ticker": "AAPL"}, "result": {"success": True}}]})
    data = client.post("/api/chat", json={"question": "Fetch Apple 10-K filings", "mode": "agent"}).json()
    res = run_chat(page, ask_scenario(200, data, "Fetch Apple 10-K filings"), tmp_path)
    assert any("Executed tool [fetch_sec_10k_filings]" in t for t in res["traces"]), res["traces"]


def test_model_html_shows_as_text(page, tmp_path):
    res = run_chat(page, ask_scenario(200, {"answer": "Risks: <b>x</b> <img src=x onerror=alert(1)>", "mode": "rag",
                                            "provider": "gemini:test", "degraded": False, "sources": []},
                                      setup=IDENTITY_MARKED), tmp_path)
    assert "<b>x</b>" not in res["html"] and "<img" not in res["html"], res["html"]
    assert "Risks:" in res["bubble"]


@pytest.mark.skipif(not MARKED or not Path(MARKED).exists(), reason="set MARKED_UMD_PATH to the pinned marked.umd.js")
def test_model_html_and_script_links_are_inert_with_real_marked(page, tmp_path):
    answer = "**Risks:** <b>x</b> and [click](javascript:alert(1)) and [10-K](https://www.sec.gov/x)"
    res = run_chat(page, ask_scenario(200, {"answer": answer, "mode": "rag", "provider": "gemini:test",
                                            "degraded": False, "sources": []}), tmp_path, marked=MARKED)
    assert "<strong>Risks:</strong>" in res["html"], res["html"]
    assert "<b>x</b>" not in res["html"] and "javascript:" not in res["html"], res["html"]
    assert 'href="https://www.sec.gov/x"' in res["html"]


def test_page_pins_marked_to_an_exact_version(page):
    src = re.search(r'<script src="([^"]*marked[^"]*)"', page).group(1)
    assert re.search(r"marked@\d+\.\d+\.\d+/", src), src


def test_typed_ticker_html_never_reaches_the_page(page, tmp_path):
    scenario = """
__h.setFetch(() => __h.respond(404, {detail: 'Could not find a US-listed company called "<b>x</b>".'}));
__h.byId('tickerInput').value = '<b>x</b>';
await searchCompany(); await __h.flush();
return {badge: __h.byId('activeCompanyBadge').innerHTML, pills: __h.byId('tickerPills').innerHTML, trace: __h.byId('traceItems').innerHTML,
        bubbles: __h.bubbles().join(' '), status: __h.byId('searchStatus').innerHTML};
"""
    res = run_chat(page, scenario, tmp_path)
    assert all(not re.search(r"<b>x</b>", v, re.I) for v in res.values()), res


def test_trace_text_is_not_html(page, tmp_path):
    res = run_chat(page, "addExecutionTrace('<img src=x onerror=alert(1)>'); return {trace: __h.byId('traceItems').innerHTML};",
                   tmp_path)
    assert "<img" not in res["trace"], res["trace"]
