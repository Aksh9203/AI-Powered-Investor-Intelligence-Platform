"""The AWS Lambda worker: the four ingestion handlers (Parse -> Extract -> Embed -> Save).

No client here can reach AWS: S3 is an in-memory fake, SSM is a botocore Stubber, and DynamoDB
runs on an in-memory fake client.
"""
import io
import json

import boto3
import pytest
from botocore.stub import Stubber
from sqlalchemy import text

from backend.config.settings import get_settings
from backend.database.dynamodb_metrics import DynamoDBMetricsStore, get_metrics_store
from backend.database.metrics import get_metrics
from backend.vectorstore.dynamodb_store import DynamoDBVectorStore, get_chunks_store
from ingestion_support import GOOD_KPIS, KX, VS, fake_llm, make_pdf, pg  # noqa: F401
from llm_fakes import ScriptedGemini
from backend.llm import gemini_client
from backend.worker import handlers

BUCKET = "reports"
UPLOAD = {"task_id": "task-1", "bucket": BUCKET, "key": "raw_reports/doc-1/tesla-2023-10k.pdf",
          "filename": "tesla-2023-10k.pdf"}


class MemoryS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = Body.encode() if isinstance(Body, str) else Body
        return {}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


def stubbed(service):
    client = boto3.client(service, region_name="us-east-1", aws_access_key_id="testing",
                          aws_secret_access_key="testing")
    stubber = Stubber(client)
    stubber.activate()
    return client, stubber


@pytest.fixture
def clients(monkeypatch):
    """The AWS clients the worker gets, by service name. A service left out raises KeyError."""
    available = {"s3": MemoryS3()}
    handlers._load_gemini_key.cache_clear()
    monkeypatch.setattr(handlers, "_client", lambda service: available[service])
    yield available
    handlers._load_gemini_key.cache_clear()


def through_step_functions(output):
    """What the next state receives: the handler's dict, JSON round-tripped, under the 256 KB payload cap."""
    payload = json.dumps(output)
    assert len(payload.encode()) < 256 * 1024
    return json.loads(payload)


def test_parse_reads_an_htm_filing(clients):
    event = {**UPLOAD, "key": "raw_reports/doc-1/AAPL_2024_10k.htm", "filename": "AAPL_2024_10k.htm"}
    clients["s3"].put_object(Bucket=BUCKET, Key=event["key"], Body=b"<html><body><p>Apple Inc. 10-K 2024 Total net sales</p></body></html>")
    parsed = through_step_functions(handlers.parse(event, None))
    stored = json.loads(clients["s3"].objects[(BUCKET, parsed["parsed_key"])])
    assert "Total net sales" in stored["text"] and stored["meta"]["year"] == "2024"


def test_four_handlers_ingest_a_pdf_into_postgres(pg, fake_llm, clients, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fake_llm()
    clients["s3"].put_object(Bucket=BUCKET, Key=UPLOAD["key"], Body=make_pdf())

    parsed = through_step_functions(handlers.parse(UPLOAD, None))
    extracted = through_step_functions(handlers.extract(parsed, None))
    embedded = through_step_functions(handlers.embed(extracted, None))

    # Save runs with no internet: only S3 and Postgres, never SSM, DynamoDB or Gemini.
    monkeypatch.delenv("GEMINI_API_KEY")
    clients.pop("ssm", None)
    def no_gemini():
        raise AssertionError("Save called Gemini")
    monkeypatch.setattr(KX, "get_llm_client", no_gemini)
    monkeypatch.setattr(VS, "get_llm_client", no_gemini)
    saved = through_step_functions(handlers.save(embedded, None))

    assert (extracted["company"], extracted["year"]) == ("Tesla", "2023")
    assert json.loads(saved["data_json"])["revenue"] == GOOD_KPIS["revenue"]
    assert saved["task_id"] == "task-1"
    assert all(key.startswith("work/task-1/") for _, key in clients["s3"].objects if key != UPLOAD["key"])
    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM document_embeddings "
                              "WHERE document_name = 'tesla-2023-10k.pdf' "
                              "AND chunk_metadata->>'company' = 'Tesla'")).scalar() >= 1
        assert c.execute(text("SELECT revenue FROM financial_metrics WHERE company = 'Tesla' AND year = '2023'")
                         ).scalar() == GOOD_KPIS["revenue"]


def test_saving_a_filing_again_replaces_its_chunks(pg, fake_llm, clients, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fake_llm()
    clients["s3"].put_object(Bucket=BUCKET, Key=UPLOAD["key"], Body=make_pdf())
    embedded = handlers.embed(handlers.extract(handlers.parse(UPLOAD, None), None), None)

    def chunks():
        with pg.connect() as c:
            return c.execute(text("SELECT count(*) FROM document_embeddings")).scalar()

    handlers.save(embedded, None)
    once = chunks()
    handlers.save(embedded, None)  # e.g. the same 10-K uploaded twice, or a retried execution
    assert chunks() == once >= 1


def parsed_event(clients):
    clients["s3"].put_object(Bucket=BUCKET, Key="work/task-1/parsed.json", Body=json.dumps(
        {"text": "Tesla, Inc. Form 10-K 2023. Revenue was $96.77B.", "meta": {"company": "Tesla", "year": "2023"}}))
    return {"task_id": "task-1", "bucket": BUCKET, "filename": "tesla-2023-10k.pdf",
            "parsed_key": "work/task-1/parsed.json", "company": "Tesla", "year": "2023"}


@pytest.mark.parametrize("step", ["extract", "embed"])
def test_gemini_429_raises_gemini_rate_limited(clients, monkeypatch, step):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini_client, "_client", ScriptedGemini(429).client)
    with pytest.raises(handlers.GeminiRateLimited):
        getattr(handlers, step)(parsed_event(clients), None)


def test_other_failures_raise_a_one_line_error(clients):
    with pytest.raises(Exception) as failure:
        handlers.parse({"task_id": "task-1", "bucket": BUCKET}, None)
    assert not isinstance(failure.value, handlers.GeminiRateLimited)
    assert "\n" not in str(failure.value)


def test_gemini_key_is_read_from_ssm_once_per_cold_start(clients, fake_llm, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY_PARAM", "/investor-intel/gemini-api-key")
    fake_llm()
    clients["ssm"], ssm = stubbed("ssm")
    ssm.add_response("get_parameter", {"Parameter": {"Value": "from-ssm"}},
                     {"Name": "/investor-intel/gemini-api-key", "WithDecryption": True})

    handlers.extract(parsed_event(clients), None)
    handlers.embed(parsed_event(clients), None)  # a second Gemini step on the same warm container

    ssm.assert_no_pending_responses()
    assert gemini_client.__class__().client is not None  # a fresh client finds the key


def test_gemini_key_from_env_skips_ssm(clients, fake_llm, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "direct-key")
    monkeypatch.setenv("GEMINI_API_KEY_PARAM", "/investor-intel/gemini-api-key")
    fake_llm()
    clients["ssm"], ssm = stubbed("ssm")  # no queued response: any SSM call raises

    handlers.extract(parsed_event(clients), None)


# ---------------------------------------------------------------- DynamoDB save path

class _InMemoryDynamoDB:
    """Minimal in-memory DynamoDB client supporting put_item, batch_write_item, query and scan."""

    def __init__(self):
        self.tables = {}

    def _table(self, name):
        return self.tables.setdefault(name, {})

    def _key(self, item):
        if "company" in item and "year" in item and "chunk_id" not in item:
            return (item["company"]["S"], item["year"]["S"])
        return (item["document_name"]["S"], item["chunk_id"]["S"])

    def put_item(self, TableName, Item):
        self._table(TableName)[self._key(Item)] = dict(Item)
        return {}

    def batch_write_item(self, RequestItems):
        for table, reqs in RequestItems.items():
            store = self._table(table)
            for req in reqs:
                if "PutRequest" in req:
                    item = req["PutRequest"]["Item"]
                    store[self._key(item)] = dict(item)
                elif "DeleteRequest" in req:
                    key = req["DeleteRequest"]["Key"]
                    store.pop(self._key(key), None)
        return {"UnprocessedItems": {}}

    def query(self, TableName, ExpressionAttributeValues, **kw):
        doc = ExpressionAttributeValues[":d"]["S"]
        company = ExpressionAttributeValues.get(":c", {}).get("S")
        year = ExpressionAttributeValues.get(":y", {}).get("S")
        items = [
            dict(item) for item in self._table(TableName).values()
            if item.get("document_name", {}).get("S") == doc
            and (company is None or item.get("company", {}).get("S") == company)
            and (year is None or item.get("year", {}).get("S") == year)
        ]
        if "Limit" in kw:
            items = items[:kw["Limit"]]
        return {"Items": items}

    def scan(self, TableName, **kw):
        return {"Items": [dict(item) for item in self._table(TableName).values()]}


@pytest.fixture
def dynamo_worker(monkeypatch):
    fake_db = _InMemoryDynamoDB()
    settings = get_settings()
    monkeypatch.setattr(settings, "DYNAMODB_METRICS_TABLE", "metrics-test")
    monkeypatch.setattr(settings, "DYNAMODB_CHUNKS_TABLE", "chunks-test")
    get_metrics_store.cache_clear()
    get_chunks_store.cache_clear()
    monkeypatch.setattr("backend.database.dynamodb_metrics.get_metrics_store",
                        lambda table: DynamoDBMetricsStore(table, client=fake_db))
    monkeypatch.setattr("backend.vectorstore.dynamodb_store.get_chunks_store",
                        lambda table: DynamoDBVectorStore(table, client=fake_db))
    yield fake_db
    get_metrics_store.cache_clear()
    get_chunks_store.cache_clear()


def test_four_handlers_ingest_a_pdf_into_dynamodb(dynamo_worker, fake_llm, clients, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fake_llm()
    clients["s3"].put_object(Bucket=BUCKET, Key=UPLOAD["key"], Body=make_pdf())

    parsed = through_step_functions(handlers.parse(UPLOAD, None))
    extracted = through_step_functions(handlers.extract(parsed, None))
    embedded = through_step_functions(handlers.embed(extracted, None))

    # Save never calls SSM or Gemini: only S3 and DynamoDB.
    monkeypatch.delenv("GEMINI_API_KEY")
    clients.pop("ssm", None)

    def no_gemini():
        raise AssertionError("Save called Gemini")

    monkeypatch.setattr(KX, "get_llm_client", no_gemini)
    monkeypatch.setattr(VS, "get_llm_client", no_gemini)
    saved = through_step_functions(handlers.save(embedded, None))

    assert (extracted["company"], extracted["year"]) == ("Tesla", "2023")
    assert json.loads(saved["data_json"])["revenue"] == GOOD_KPIS["revenue"]
    assert len(dynamo_worker.tables["chunks-test"]) >= 1
    rows = get_metrics()
    assert len(rows) == 1
    assert rows[0]["company"] == "Tesla" and rows[0]["revenue"] == str(GOOD_KPIS["revenue"])


def test_saving_a_filing_again_replaces_its_chunks_in_dynamodb(dynamo_worker, fake_llm, clients, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fake_llm()
    clients["s3"].put_object(Bucket=BUCKET, Key=UPLOAD["key"], Body=make_pdf())
    embedded = handlers.embed(handlers.extract(handlers.parse(UPLOAD, None), None), None)

    handlers.save(embedded, None)
    once = len(dynamo_worker.tables["chunks-test"])
    handlers.save(embedded, None)
    assert len(dynamo_worker.tables["chunks-test"]) == once >= 1
    assert len(dynamo_worker.tables["metrics-test"]) == 1
