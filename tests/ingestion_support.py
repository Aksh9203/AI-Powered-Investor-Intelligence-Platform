"""Fakes and fixtures shared by the ingestion tests.

No LLM, S3, Step Functions or DynamoDB call leaves the process: the clients are replaced at their
boundaries, and DynamoDB runs on a botocore Stubber with dummy credentials. Postgres tests use the `pg` fixture: a fresh database on the server named by
TEST_DATABASE_URL, dropped afterwards. They skip when it is unset or unreachable.
"""
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import boto3
import pymupdf
import pytest
from botocore.stub import Stubber
from sqlalchemy import create_engine, text

import backend.rag  # noqa: F401  (package __init__ shadows the submodule names, so use sys.modules)
import backend.vectorstore  # noqa: F401
import backend.database  # noqa: F401
from backend.config.settings import get_settings
from backend.ingestion.s3_upload import s3_uploader
from backend.ingestion.step_functions_trigger import step_functions_trigger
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

    def complete(self, prompt, **kw):
        self.generate_calls += 1
        time.sleep(self.delay)  # stands in for the blocking network call of the real SDKs
        if self.fail_generate:
            raise RuntimeError("LLM unavailable")
        text_ = self.raw if self.raw is not None else json.dumps(self.kpis)
        return {"text": text_, "degraded_reason": None, "provider": "fake"}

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
def pg(real_postgres_url, monkeypatch):
    """Points DATABASE_URL at a fresh database; the app's engine creates the schema on first connect."""
    admin = create_engine(real_postgres_url, isolation_level="AUTOCOMMIT")
    database = f"invint_test_{uuid.uuid4().hex[:8]}"
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{database}"'))
    monkeypatch.setattr(get_settings(), "DATABASE_URL",
                        real_postgres_url.set(database=database).render_as_string(hide_password=False))
    PG.get_engine.cache_clear()
    yield PG.get_engine()
    PG.get_engine().dispose()
    PG.get_engine.cache_clear()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE "{database}" WITH (FORCE)'))
    admin.dispose()


class FakeS3:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def put_object(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return {}


class FakeSFN:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def start_execution(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return {"executionArn": "arn:aws:states:us-east-1:000000000000:execution:fake:" + kw["name"]}


@pytest.fixture
def fake_aws(monkeypatch, tmp_path):
    s3, sfn = FakeS3(), FakeSFN()
    monkeypatch.setattr(s3_uploader, "_s3_client", s3)
    monkeypatch.setattr(step_functions_trigger, "_client", sfn)
    monkeypatch.setattr(sys.modules["backend.ingestion.s3_upload"].settings, "LOCAL_DATA_DIR", str(tmp_path))
    return s3, sfn


class FakeTaskStore:
    """In-memory stand-in for backend.database.tasks with the same row shape."""

    def __init__(self):
        self.rows, self.history, self.touched = {}, [], []

    def create_task(self, task_id, filename, mode="local"):
        self.rows[task_id] = {"task_id": task_id, "filename": filename, "status": "queued", "progress": 0,
                              "message": None, "data": None, "mode": mode, "execution_arn": None,
                              "updated_at": datetime.now(timezone.utc).isoformat()}

    def update_task(self, task_id, status, progress, message, data=None):
        import backend.database.tasks as tasks
        if task_id not in self.rows:
            raise tasks.TaskNotFound(task_id)
        if self.rows[task_id]["status"] in tasks.TERMINAL_STATUSES:
            raise tasks.TaskAlreadyFinished(task_id)
        self.rows[task_id].update(status=status, progress=progress, message=message, data=data,
                                  updated_at=datetime.now(timezone.utc).isoformat())
        self.history.append((status, message))

    def touch(self, task_id):
        self.touched.append(task_id)

    def get_task(self, task_id):
        row = self.rows.get(task_id)
        return dict(row) if row else None


def install_task_store(monkeypatch, store=None):
    """Makes `store` (default: a fresh FakeTaskStore) back backend.database.tasks."""
    import backend.database.tasks as tasks
    store = store or FakeTaskStore()
    for name in ("create_task", "update_task", "set_execution", "get_task", "touch"):
        monkeypatch.setattr(tasks, name, getattr(store, name, None))
    return store


@pytest.fixture
def task_store(monkeypatch):
    return install_task_store(monkeypatch)


@pytest.fixture
def dynamo(monkeypatch):
    """
    The DynamoDB task store on a stubbed client, installed as backend.database.tasks. Queue
    responses on `.stub`; `.sent` lists each (operation, params) the app sent, in order.
    """
    import backend.database.tasks as tasks
    store = tasks.DynamoDBTaskStore("tasks-test")
    store._client = boto3.client("dynamodb", region_name="us-east-1",
                                 aws_access_key_id="testing", aws_secret_access_key="testing")
    sent = []
    store._client.meta.events.register(
        "provide-client-params.dynamodb.*", lambda params, model, **kw: sent.append((model.name, dict(params))))
    install_task_store(monkeypatch, store)
    with Stubber(store._client) as stub:
        yield SimpleNamespace(store=store, stub=stub, sent=sent)
        stub.assert_no_pending_responses()


TEST_RUN_STARTED = datetime.now(timezone.utc).isoformat()  # recent, so an unfinished item isn't stale


def dynamo_item(task_id="t1", status="queued", progress=0, message=None, data=None, execution_arn=None,
                updated_at=None):
    """A task item as DynamoDB returns it: what the app or the state machine wrote."""
    item = {"task_id": {"S": task_id}, "filename": {"S": "a.pdf"}, "mode": {"S": "aws"},
            "status": {"S": status}, "progress": {"N": str(progress)},
            "created_at": {"S": "2026-11-25T10:00:00+00:00"},
            "updated_at": {"S": updated_at or TEST_RUN_STARTED},
            "expires_at": {"N": "1766656800"}}
    if message is not None:
        item["message"] = {"S": message}
    if data is not None:
        item["data"] = {"S": json.dumps(data)}
    if execution_arn is not None:
        item["execution_arn"] = {"S": execution_arn}
    return item


def run_pipeline(monkeypatch, pdf=None, filename="tesla-2023-10k.pdf"):
    """Run the local worker for one upload; return the (status, message) updates it recorded."""
    store = install_task_store(monkeypatch)
    store.create_task("task-1", filename)
    ingestion.process_document_pipeline("task-1", pdf or make_pdf(), filename, {"document_id": "doc-1"})
    return store.history
