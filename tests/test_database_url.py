import contextlib
import os
import socket
import subprocess
import sys
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text

from backend.config.settings import get_settings
from backend.database.postgres_sql import create_database, get_engine

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SSL_OR_GSS_REQUEST = (80877103, 80877104)


@pytest.fixture
def fake_postgres():
    """Loopback server that declines SSL like a local Docker Postgres, records each startup packet, then hangs up."""
    server = socket.create_server(("127.0.0.1", 0))
    startups = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn, conn.makefile("rb") as stream:
                while True:
                    length = int.from_bytes(stream.read(4), "big")
                    body = stream.read(length - 4)
                    if int.from_bytes(body[:4], "big") in SSL_OR_GSS_REQUEST:
                        conn.sendall(b"N")
                        continue
                    params = body[4:].split(b"\0")
                    startups.append({k.decode(): v.decode() for k, v in zip(params[::2], params[1::2]) if k})
                    break

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], startups
    server.close()


def _run(args, database_url):
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO_ROOT,
        env={**os.environ, "DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_get_engine_connects_to_database_url(fake_postgres):
    port, startups = fake_postgres

    _run(["-c", "from backend.database import get_engine; get_engine().connect()"],
         f"postgresql://alice:pw@127.0.0.1:{port}/appdb")

    assert startups and startups[0]["user"] == "alice" and startups[0]["database"] == "appdb"


def test_get_engine_returns_one_shared_engine():
    assert get_engine() is get_engine()


def test_get_engine_pool_uses_the_settings_and_pings_before_use(monkeypatch):
    monkeypatch.setattr(get_settings(), "DB_POOL_SIZE", 3)
    monkeypatch.setattr(get_settings(), "DB_MAX_OVERFLOW", 7)
    get_engine.cache_clear()
    try:
        pool = get_engine().pool
        assert (pool.size(), pool._max_overflow, pool._pre_ping) == (3, 7, True)
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def test_create_database_uses_database_url_without_requiring_ssl(fake_postgres, monkeypatch):
    port, startups = fake_postgres
    # Patch the shared Settings object: modules keep a reference to it, so a fresh one would leak.
    monkeypatch.setattr(get_settings(), "DATABASE_URL", f"postgresql://alice:pw@127.0.0.1:{port}/appdb")
    with contextlib.suppress(Exception):
        create_database()

    assert startups and startups[0]["user"] == "alice" and startups[0]["database"] == "postgres"


def test_readme_create_table_command_reaches_the_database(fake_postgres):
    port, startups = fake_postgres

    result = _run(["backend/database/create_table.py"], f"postgresql://alice:pw@127.0.0.1:{port}/appdb")

    assert "ModuleNotFoundError" not in result.stderr
    assert startups, result.stderr


def test_readme_create_table_command_creates_schema(real_postgres_url):
    database_url = real_postgres_url.set(database=f"invint_test_{uuid.uuid4().hex[:8]}")
    admin = create_engine(real_postgres_url, isolation_level="AUTOCOMMIT")
    try:
        # The README's form: a bare postgresql:// URL naming a database that doesn't exist yet.
        readme_url = database_url.set(drivername="postgresql").render_as_string(hide_password=False)
        result = _run(["backend/database/create_table.py"], readme_url)
        assert result.returncode == 0, result.stderr

        engine = create_engine(database_url)
        with engine.connect() as conn:
            tables = conn.execute(text(
                "SELECT to_regclass('financial_metrics') IS NOT NULL, to_regclass('document_embeddings') IS NOT NULL"
            )).one()
        engine.dispose()
        assert tables == (True, True)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{database_url.database}" WITH (FORCE)'))
        admin.dispose()
