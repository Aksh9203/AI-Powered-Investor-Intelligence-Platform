"""AWS Lambda handlers for the ingestion state machine: Parse -> Extract -> Embed -> Save.

Step Functions passes each handler's returned dict to the next one. Payloads are capped at
256 KB, so the text, KPIs and vectors go to the upload's bucket under work/{task_id}/.
"""
import json
import logging
import os
from functools import cache, wraps

import boto3
from google.genai import errors as genai_errors

from backend.database.save_metrics import save_metrics
from backend.ingestion import pipeline
from backend.ingestion.document_parser import document_parser
from backend.vectorstore.pgvector_store import vector_store

logger = logging.getLogger("backend.worker")


class GeminiRateLimited(Exception):
    """Gemini answered 429 (rate limit or quota). The state machine retries on this class name."""


class StepFailed(Exception):
    """Any other failure, with the one-line message the state machine shows the user."""


@cache
def _client(service):
    return boto3.client(service)  # one per container; Lambda sets the region and credentials


@cache
def _load_gemini_key():
    """Once per cold start: the Gemini key from the SSM SecureString in GEMINI_API_KEY_PARAM, unless GEMINI_API_KEY is set."""
    if not os.environ.get("GEMINI_API_KEY"):
        name = os.environ["GEMINI_API_KEY_PARAM"]
        os.environ["GEMINI_API_KEY"] = _client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def _rate_limited(exc):
    while exc is not None:  # GeminiClient wraps the SDK's error, so walk the cause chain
        if isinstance(exc, genai_errors.APIError) and exc.code == 429:
            return True
        exc = exc.__cause__
    return False


def _step(fn):
    @wraps(fn)
    def handler(event, context=None):
        try:
            return fn(event)
        except Exception as exc:
            logger.exception(f"{fn.__name__} failed")
            if _rate_limited(exc):
                raise GeminiRateLimited("Gemini rate limit or quota exceeded") from exc
            raise StepFailed(pipeline.failure_reason(exc)) from exc
    return handler


def _put_json(event, name, value):
    key = f"work/{event['task_id']}/{name}"
    _client("s3").put_object(Bucket=event["bucket"], Key=key, Body=json.dumps(value), ContentType="application/json")
    return key


def _get(event, key):
    return _client("s3").get_object(Bucket=event["bucket"], Key=key)["Body"].read()


@_step
def parse(event):
    full_text, meta = document_parser.parse_document_bytes(_get(event, event["key"]), event["filename"])
    parsed_key = _put_json(event, "parsed.json", {"text": full_text, "meta": meta})
    return {"task_id": event["task_id"], "bucket": event["bucket"], "filename": event["filename"], "parsed_key": parsed_key}


@_step
def extract(event):
    _load_gemini_key()
    parsed = json.loads(_get(event, event["parsed_key"]))
    kpis = pipeline.extract_kpis(parsed["text"], parsed["meta"])
    return {**event, "kpis_key": _put_json(event, "kpis.json", kpis), "company": kpis["company"], "year": kpis["year"]}


@_step
def embed(event):
    _load_gemini_key()
    full_text = json.loads(_get(event, event["parsed_key"]))["text"]
    chunks = pipeline.chunk(full_text, event, document_id=event["task_id"])
    rows = vector_store.embed_chunks(chunks, document_name=event["filename"])
    return {**event, "chunks_key": _put_json(event, "chunks.json", rows)}


@_step
def save(event):
    """Writes embedded chunks and extracted KPIs to DynamoDB (AWS mode) or Postgres (when DATABASE_URL is used)."""
    kpis = json.loads(_get(event, event["kpis_key"]))
    vector_store.insert_rows(json.loads(_get(event, event["chunks_key"])))
    save_metrics(company=kpis["company"], year=int(kpis["year"]), metrics=kpis)
    return {**event, "data_json": json.dumps(kpis)}
