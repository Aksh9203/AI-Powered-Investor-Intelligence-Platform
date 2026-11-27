"""The AWS Lambda worker: the four ingestion handlers and the RDS auto-stop handler.

No client here can reach AWS: S3 is an in-memory fake and SSM, RDS and CloudWatch are
botocore Stubbers, which raise on any call that has no queued response.
"""
import io
import json

import boto3
import pytest
from botocore.stub import ANY, Stubber
from sqlalchemy import text

from ingestion_support import GOOD_KPIS, KX, VS, fake_llm, make_pdf, pg  # noqa: F401
from llm_fakes import ScriptedGemini
from backend.llm import gemini_client
from backend.worker import autostop, handlers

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
    monkeypatch.setattr(autostop, "_client", lambda service: available[service])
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


def test_saving_a_filing_again_replaces_its_rows(pg, fake_llm, clients, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fake_llm()
    clients["s3"].put_object(Bucket=BUCKET, Key=UPLOAD["key"], Body=make_pdf())
    embedded = handlers.embed(handlers.extract(handlers.parse(UPLOAD, None), None), None)

    def counts():
        with pg.connect() as c:
            return (c.execute(text("SELECT count(*) FROM document_embeddings")).scalar(),
                    c.execute(text("SELECT count(*) FROM financial_metrics")).scalar())

    handlers.save(embedded, None)
    once = counts()
    handlers.save(embedded, None)  # e.g. the same 10-K uploaded twice, or a retried execution
    assert counts() == once and once[0] >= 1 and once[1] == 1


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


# ---------------------------------------------------------------- auto-stop

@pytest.fixture
def rds_and_cloudwatch(clients, monkeypatch):
    monkeypatch.setenv("RDS_INSTANCE_ID", "investor-intelligence-db")
    monkeypatch.setenv("IDLE_MINUTES", "60")
    clients["rds"], rds = stubbed("rds")
    clients["cloudwatch"], cloudwatch = stubbed("cloudwatch")
    return rds, cloudwatch


DB = {"DBInstanceIdentifier": "investor-intelligence-db"}


def instance_is(rds, status):
    rds.add_response("describe_db_instances",
                     {"DBInstances": [{"DBInstanceIdentifier": DB["DBInstanceIdentifier"], "DBInstanceStatus": status}]},
                     DB)


def connections_were(cloudwatch, values):
    cloudwatch.add_response("get_metric_data", {"MetricDataResults": [{"Id": "connections", "Values": values}]}, {
        "MetricDataQueries": [{"Id": "connections", "MetricStat": {
            "Metric": {"Namespace": "AWS/RDS", "MetricName": "DatabaseConnections",
                       "Dimensions": [{"Name": "DBInstanceIdentifier", "Value": DB["DBInstanceIdentifier"]}]},
            "Period": 300, "Stat": "Maximum"}}],
        "StartTime": ANY, "EndTime": ANY})


def test_autostop_stops_an_idle_instance(rds_and_cloudwatch):
    rds, cloudwatch = rds_and_cloudwatch
    instance_is(rds, "available")
    connections_were(cloudwatch, [0.0] * 12)
    rds.add_response("stop_db_instance", {}, DB)

    assert autostop.handler({}, None)["stopped"] is True
    rds.assert_no_pending_responses()


@pytest.mark.parametrize("values", [[0.0, 2.0, 0.0], []], ids=["recent connection", "no datapoints"])
def test_autostop_keeps_running_without_proof_of_idleness(rds_and_cloudwatch, values):
    rds, cloudwatch = rds_and_cloudwatch
    instance_is(rds, "available")
    connections_were(cloudwatch, values)  # no stop_db_instance queued: a stop call would raise

    assert autostop.handler({}, None)["stopped"] is False
    cloudwatch.assert_no_pending_responses()


def test_autostop_leaves_an_instance_that_is_not_available(rds_and_cloudwatch):
    rds, cloudwatch = rds_and_cloudwatch
    instance_is(rds, "stopped")  # no metric query or stop queued

    assert autostop.handler({}, None)["stopped"] is False
    rds.assert_no_pending_responses()
