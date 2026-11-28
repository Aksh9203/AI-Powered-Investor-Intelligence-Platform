import pytest
from fastapi.testclient import TestClient
from backend.app import app
from backend.config.settings import get_settings
from backend.routes import ingestion
from ingestion_support import fake_aws, make_pdf, task_store  # noqa: F401

client = TestClient(app)
settings = get_settings()


def test_api_key_enforcement():
    """Verify that when API_KEY is set in settings, endpoints enforce X-API-Key."""
    # Temporarily set API_KEY
    original_key = settings.API_KEY
    settings.API_KEY = "test-secret-key-123"

    try:
        # 1. Request without API key should be rejected with 401
        res = client.post("/api/chat", json={"question": "What is Apple's revenue?"})
        assert res.status_code == 401, f"Expected 401, got {res.status_code}"
        print("[PASS] Unauthorized request correctly blocked with 401")

        # 2. Request with invalid API key should be rejected with 401
        res = client.post(
            "/api/chat",
            json={"question": "What is Apple's revenue?"},
            headers={"X-API-Key": "wrong-key"}
        )
        assert res.status_code == 401, f"Expected 401, got {res.status_code}"
        print("[PASS] Invalid API key request correctly blocked with 401")

        # 3. Request with valid API key should succeed with 200
        res = client.post(
            "/api/chat",
            json={"question": "What is Apple's revenue?"},
            headers={"X-API-Key": "test-secret-key-123"}
        )
        assert res.status_code == 200, f"Expected 200, got {res.status_code}"
        print("[PASS] Valid API key request succeeded with 200")

    finally:
        # Restore original key
        settings.API_KEY = original_key


def test_public_routes_remain_accessible():
    """Verify that health check and dashboard HTML do not require API keys."""
    res = client.get("/health")
    assert res.status_code == 200
    print("[PASS] /health remains publicly accessible")

    res = client.get("/")
    assert res.status_code == 200
    print("[PASS] Dashboard UI remains publicly accessible")


def test_rate_limiting():
    """Verify that exceeding rate limit triggers 429 Too Many Requests."""
    blocked = False
    for i in range(25):
        # Empty payload returns 400 immediately in 0.1ms, avoiding external DB/LLM calls
        res = client.post("/api/chat", json={"question": ""})
        if res.status_code == 429:
            blocked = True
            print(f"[PASS] Rate limiter successfully triggered HTTP 429 on request #{i+1}")
            break

    assert blocked, "Rate limit should have triggered 429 after 20 requests/minute"


@pytest.mark.parametrize("over_by, status", [(0, 200), (1, 413)], ids=["at the limit", "one byte over"])
def test_upload_size_limit(task_store, fake_aws, monkeypatch, over_by, status):
    pdf = make_pdf()
    monkeypatch.setattr(ingestion, "MAX_UPLOAD_BYTES", len(pdf) - over_by)
    monkeypatch.setattr(ingestion, "process_document_pipeline", lambda **kw: None)
    res = client.post("/api/upload", files={"file": ("tesla-2023-10k.pdf", pdf, "application/pdf")})
    assert res.status_code == status, res.json()
    if status == 413:
        assert "limit" in res.json()["detail"] and task_store.rows == {}


def test_oversized_upload_is_refused_before_its_body_is_parsed(task_store):
    # Not a valid multipart body: only a check of Content-Length, before parsing, can answer 413 here.
    body = b"0" * (ingestion.MAX_UPLOAD_BYTES + 2**20 + 1)
    res = client.post("/api/upload", content=body, headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert res.status_code == 413, res.text
    assert "limit" in res.json()["detail"] and task_store.rows == {}
