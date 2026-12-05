import ipaddress
import os
import socket

import pytest

# Set before any backend import: Settings is lru_cached, and env vars win over .env
# (load_dotenv in postgres_sql never overrides them either).
os.environ.update({
    "GEMINI_API_KEY": "",
    "API_KEY": "",
    "SENTRY_DSN": "",
    "AWS_ACCESS_KEY_ID": "",
    "AWS_SECRET_ACCESS_KEY": "",
    "AWS_SESSION_TOKEN": "",
    "AWS_SHARED_CREDENTIALS_FILE": os.path.join(os.path.dirname(__file__), "no-such-aws-credentials"),
    "AWS_CONFIG_FILE": os.path.join(os.path.dirname(__file__), "no-such-aws-config"),
    "AWS_EC2_METADATA_DISABLED": "true",
    "STEP_FUNCTIONS_STATE_MACHINE_ARN": "",
    "DYNAMODB_TASKS_TABLE": "",
    "DYNAMODB_METRICS_TABLE": "",
    "DYNAMODB_CHUNKS_TABLE": "",
    # psycopg2 connects from C, so the socket guard below can't see it.
    "DATABASE_URL": "postgresql://postgres:postgres@127.0.0.1:5432/investor_intelligence",
})


def _is_loopback(address) -> bool:
    if not isinstance(address, tuple):
        return True  # AF_UNIX path
    host = address[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def block_network(request, monkeypatch):
    """Fail any Python-level connect to a non-loopback host unless the test is marked live.
    Native clients (yfinance's curl_cffi, psycopg2) bypass this, so fake them at the tool boundary."""
    if request.node.get_closest_marker("live"):
        return
    real_connect = socket.socket.connect

    def guarded_connect(sock, address):
        if not _is_loopback(address):
            raise RuntimeError(f"Network access blocked in tests: {address!r}. Mark the test @pytest.mark.live.")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


@pytest.fixture
def real_postgres_url():
    """Admin URL of a real Postgres for DB tests, from TEST_DATABASE_URL. Skips when unset or unreachable."""
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL is not set")
    from sqlalchemy import create_engine, make_url
    url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg2")
    engine = create_engine(url)
    try:
        engine.connect().close()
    except Exception as exc:
        pytest.skip(f"Postgres at TEST_DATABASE_URL is unreachable: {exc}")
    finally:
        engine.dispose()
    return url


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    from backend.config.security import limiter
    limiter.reset()


@pytest.fixture
def fake_market_data(monkeypatch):
    """Replace the Yahoo Finance and SEC EDGAR network boundary with canned data."""
    from backend.tools.sec_edgar_tool import sec_edgar_tool
    from backend.tools.yahoo_finance_tool import yahoo_finance_tool

    monkeypatch.setattr(yahoo_finance_tool, "fetch_live_market_data", lambda ticker: {
        "success": True,
        "ticker": ticker,
        "current_price": "$123.45",
        "day_change": "+1.00%",
        "market_cap": "$1.00T",
    })
    monkeypatch.setattr(sec_edgar_tool, "fetch_recent_10k_filings", lambda ticker, limit_years=5: {
        "success": True,
        "filings": [{"year": "2024", "report_date": "2024-09-28", "filing_date": "2024-11-01",
                     "url": "https://www.sec.gov/fake-10k"}],
    })
