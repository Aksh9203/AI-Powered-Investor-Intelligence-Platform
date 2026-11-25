"""CORS never echoes an unlisted origin, and the default rate limit covers the API routes.
Settings and the app are built once at import, so each case boots the app in a fresh process."""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

PREFLIGHT = """
r = client.options("/api/metrics", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"})
print(json.dumps({"origin": r.headers.get("access-control-allow-origin"),
                  "credentials": r.headers.get("access-control-allow-credentials")}))
"""


def _run_app(code, **env):
    """Runs code against a TestClient of the real app; env values of None are removed. Returns the printed JSON."""
    full_env = {**os.environ, **{k: v for k, v in env.items() if v is not None}}
    for key in [k for k, v in env.items() if v is None]:
        full_env.pop(key, None)
    script = "import json\nfrom fastapi.testclient import TestClient\nfrom backend.app import app\nclient = TestClient(app)\n" + code
    out = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT, env=full_env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _preflight(origin, allowed_origins):
    return _run_app(f"ORIGIN = {origin!r}\n" + PREFLIGHT, ALLOWED_ORIGINS=allowed_origins)


def test_default_cors_does_not_echo_a_foreign_origin():
    assert _preflight("https://evil.example", None)["origin"] != "https://evil.example"


def test_default_cors_allows_the_local_dashboard():
    assert _preflight("http://localhost:8000", None)["origin"] == "http://localhost:8000"


def test_wildcard_cors_returns_literal_star_without_credentials():
    res = _preflight("https://evil.example", "*")
    assert res == {"origin": "*", "credentials": None}


def test_explicit_cors_list_allows_a_listed_origin():
    res = _preflight("https://app.example", "https://app.example,https://other.example")
    assert res["origin"] == "https://app.example"
    assert _preflight("https://evil.example", "https://app.example")["origin"] is None


def test_default_rate_limit_applies_to_undecorated_api_routes_but_not_health():
    res = _run_app("""
metrics = [client.get("/api/metrics").status_code for _ in range(5)]
health = [client.get("/health").status_code for _ in range(10)]
page = [client.get("/").status_code for _ in range(10)]
polls = [client.get("/api/tasks/no-such-task").status_code for _ in range(10)]
from fastapi import APIRouter
router = APIRouter()
router.post("/undecorated")(lambda: {})
app.include_router(router, prefix="/api")
undecorated = [client.post("/api/undecorated").status_code for _ in range(5)]
print(json.dumps({"metrics": metrics, "health": health, "page": page, "polls": polls, "undecorated": undecorated}))
""", RATE_LIMIT_PER_MINUTE="3/minute")
    assert res["metrics"] == [200, 200, 200, 429, 429]
    # A route inside an included router, not declared on the app itself.
    assert res["undecorated"] == [200, 200, 200, 429, 429]
    assert set(res["health"]) == {200}
    assert set(res["page"]) == {200}
    assert 429 not in res["polls"]
