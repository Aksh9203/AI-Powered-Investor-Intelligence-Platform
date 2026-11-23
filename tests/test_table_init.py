import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from backend.app import app
from backend.config.settings import get_settings
from backend.database import create_table
from backend.database.postgres_sql import get_engine


@pytest.fixture
def use_database_url(monkeypatch):
    # Patch the shared Settings object: modules keep a reference to it, so a fresh one would leak.
    def use(url):
        monkeypatch.setattr(get_settings(), "DATABASE_URL", url)
        get_engine.cache_clear()

    yield use
    get_engine().dispose()
    monkeypatch.undo()
    get_engine.cache_clear()


def test_tables_are_created_when_the_database_comes_up_after_startup(tmp_path, use_database_url, monkeypatch):
    # SQLite stands in for Postgres: the file's directory missing means "not up yet".
    db_dir = tmp_path / "pgdata"
    use_database_url(f"sqlite:///{db_dir / 'app.db'}")
    monkeypatch.setattr(create_table, "SCHEMA", [
        "CREATE TABLE IF NOT EXISTS financial_metrics (company TEXT, year TEXT, created_at TEXT)",
    ], raising=False)

    with TestClient(app) as client:
        assert client.get("/health").json()["database_connected"] is False

        db_dir.mkdir()
        assert client.get("/api/metrics").status_code == 200
        with sqlite3.connect(db_dir / "app.db") as db:
            assert db.execute("SELECT name FROM sqlite_master WHERE name = 'financial_metrics'").fetchone()

            # Once created, later requests don't run the schema again.
            db.execute("DROP TABLE financial_metrics")
        for _ in range(3):
            client.get("/health")
            client.get("/api/metrics")
        with sqlite3.connect(db_dir / "app.db") as db:
            assert db.execute("SELECT name FROM sqlite_master WHERE name = 'financial_metrics'").fetchone() is None


def test_tables_are_created_when_postgres_database_appears_after_startup(real_postgres_url, use_database_url):
    database_url = real_postgres_url.set(database=f"invint_test_{uuid.uuid4().hex[:8]}")
    admin = create_engine(real_postgres_url, isolation_level="AUTOCOMMIT")
    use_database_url(database_url.render_as_string(hide_password=False))
    try:
        with TestClient(app) as client:
            assert client.get("/health").json()["database_connected"] is False

            with admin.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{database_url.database}"'))
            assert client.get("/api/metrics").status_code == 200
            assert {"financial_metrics", "document_embeddings"} <= set(inspect(get_engine()).get_table_names())
    finally:
        get_engine().dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{database_url.database}" WITH (FORCE)'))
        admin.dispose()
