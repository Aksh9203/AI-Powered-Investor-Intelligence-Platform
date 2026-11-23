"""Fakes and fixtures shared by the ingestion tests.

No LLM, S3 or Step Functions call leaves the process: the clients are replaced at their
boundaries. Postgres tests use the `pg` fixture, which runs only when TEST_POSTGRES_PORT
names a throwaway local database (its tables are truncated), and skips otherwise.
"""
import asyncio
import json
import os
import sys
import time

import pymupdf
import pytest
from sqlalchemy import text

import backend.rag  # noqa: F401  (package __init__ shadows the submodule names, so use sys.modules)
import backend.vectorstore  # noqa: F401
import backend.database  # noqa: F401
from backend.routes import ingestion

KX = sys.modules["backend.rag.kpi_extractor"]
VS = sys.modules["backend.vectorstore.pgvector_store"]
SM = sys.modules["backend.database.save_metrics"]
PG = sys.modules["backend.database.postgres_sql"]

GOOD_KPIS = {"company": "Tesla", "year": "2023", "revenue": 96773000000, "net_income": 14974000000,
             "operating_income": 8891000000, "cash_flow": 13256000000, "total_assets": 106618000000,
             "total_liabilities": 43009000000, "growth_drivers": ["x"], "risk_factors": ["y"]}


def make_pdf(body="Tesla, Inc. Annual Report on Form 10-K for fiscal year 2023.") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if body:
        page.insert_text((72, 72), body)
    data = doc.tobytes()
    doc.close()
    return data


class FakeLLM:
    def __init__(self, kpis=None, raw=None, fail_generate=False, fail_embed=False, delay=0.0):
        self.kpis, self.raw = kpis or GOOD_KPIS, raw
        self.fail_generate, self.fail_embed, self.delay = fail_generate, fail_embed, delay
        self.generate_calls = 0

    def generate_text(self, prompt, **kw):
        self.generate_calls += 1
        time.sleep(self.delay)  # stands in for the blocking network call of the real SDKs
        if self.fail_generate:
            raise RuntimeError("LLM unavailable")
        return self.raw if self.raw is not None else json.dumps(self.kpis)

    def get_embedding(self, text_):
        if self.fail_embed:
            raise RuntimeError("embedding quota exceeded")
        return [0.1] * 1536


class FakeEngine:
    """Stands in for a SQLAlchemy engine; `fail_on` makes the Nth execute raise."""

    def __init__(self, fail_on=None):
        self.fail_on, self.executed, self.committed = fail_on, [], []

    def begin(self):
        engine = self

        class Tx:
            def __enter__(self):
                self.pending = []
                return self

            def execute(self, stmt, params=None):
                if engine.fail_on is not None and len(engine.executed) + 1 == engine.fail_on:
                    raise RuntimeError("invalid byte sequence")
                engine.executed.append(params)
                self.pending.append(params)

            def __exit__(self, exc_type, *a):
                if exc_type is None:
                    engine.committed.extend(self.pending)
                return False
        return Tx()


@pytest.fixture
def fake_llm(monkeypatch):
    def install(**kw):
        llm = FakeLLM(**kw)
        monkeypatch.setattr(KX, "get_llm_client", lambda: llm)
        monkeypatch.setattr(VS, "get_llm_client", lambda: llm)
        return llm
    return install


@pytest.fixture
def db_down(monkeypatch):
    def refuse(*a, **kw):
        raise ConnectionError("could not connect to server: Connection refused")
    monkeypatch.setattr(PG, "get_engine", refuse)
    monkeypatch.setattr(SM, "get_engine", refuse)


@pytest.fixture
def stored(monkeypatch):
    """Replace both DB writes of the pipeline with in-memory lists."""
    saved = {"chunks": [], "metrics": []}

    def add_chunks(chunks, document_name=None):
        saved["chunks"].extend(chunks)
        return len(chunks)
    monkeypatch.setattr(VS.vector_store, "add_chunks", add_chunks)
    monkeypatch.setattr(SM, "save_metrics", lambda company, year, metrics: saved["metrics"].append(
        {"company": company, "year": year, "metrics": metrics}))
    return saved


@pytest.fixture
def pg(monkeypatch):
    port = os.environ.get("TEST_POSTGRES_PORT")
    if not port:
        pytest.skip("set TEST_POSTGRES_PORT to a throwaway local Postgres to run DB tests")
    for k, v in {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": port, "POSTGRES_USER": "postgres",
                 "POSTGRES_PASSWORD": os.environ.get("TEST_POSTGRES_PASSWORD", "postgres"),
                 "POSTGRES_DATABASE": "postgres", "POSTGRES_SSLMODE": "disable"}.items():
        monkeypatch.setenv(k, v)
    engine = PG.get_engine()
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception:
        pytest.skip(f"Postgres not reachable on 127.0.0.1:{port}")
    from backend.database.create_table import create_tables
    create_tables()
    with engine.begin() as c:
        c.execute(text("TRUNCATE financial_metrics, document_embeddings RESTART IDENTITY"))
    yield engine
    engine.dispose()


def run_pipeline(monkeypatch, pdf=None, filename="tesla-2023-10k.pdf"):
    """Run the local worker for one upload; return the (status, message) updates it published."""
    events = []

    async def record(task_id, status, progress, message, data=None):
        events.append((status, message))
    monkeypatch.setattr(ingestion.ws_manager, "broadcast_status", record)
    asyncio.run(ingestion.process_document_pipeline("task-1", pdf or make_pdf(), filename, {"document_id": "doc-1"}))
    return events
