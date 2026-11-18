from fastapi.testclient import TestClient
from backend.app import app

client = TestClient(app)

def test_health():
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"
    print("[PASS] /health passed:", data)

def test_dashboard_render():
    res = client.get("/")
    assert res.status_code == 200
    assert ("AI-Powered Investor Intelligence Platform" in res.text or "Apex Intelligence" in res.text)
    print("[PASS] GET / (Dashboard HTML) passed")

def test_metrics_api():
    res = client.get("/api/metrics")
    assert res.status_code == 200
    metrics = res.json()
    assert len(metrics) > 0
    print(f"[PASS] GET /api/metrics passed ({len(metrics)} companies loaded)")

def test_chat_research(fake_market_data):
    payload = {"query": "Give me a research report on Apple"}
    res = client.post("/chat", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert "response" in data
    assert len(data["response"]) > 0
    assert data["agentic"] is True
    assert "$123.45" in data["response"]
    print("[PASS] POST /chat (Research Agent Mode) passed")

def test_chat_rag():
    payload = {"query": "What is the revenue for Q3?"}
    res = client.post("/chat", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert "response" in data
    print("[PASS] POST /chat (Standard RAG Mode) passed")

def test_api_chat_prefix():
    payload = {"question": "What are Apple's main risks?"}
    res = client.post("/api/chat", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert "answer" in data
    print("[PASS] POST /api/chat (Dashboard Frontend Route) passed")
