import os
import sys
sys.path.insert(0, os.path.abspath("."))

from fastapi.testclient import TestClient
from backend.app import app
from backend.config.settings import get_settings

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


if __name__ == "__main__":
    test_public_routes_remain_accessible()
    test_api_key_enforcement()
    test_rate_limiting()
    print("All security and rate-limiting tests passed successfully!")
