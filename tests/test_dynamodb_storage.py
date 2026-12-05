"""Tests for the AWS-mode DynamoDB metrics store and DynamoDB vector store.

Every call runs against botocore Stubbers or an in-memory fake client; nothing touches AWS.
"""
import json
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber
from fastapi.testclient import TestClient

from backend.app import app
from backend.config.settings import get_settings
from backend.database.dynamodb_metrics import DynamoDBMetricsStore, get_metrics_store
from backend.database.metrics import get_metrics
from backend.database.save_metrics import save_metrics
from backend.vectorstore.dynamodb_store import (
    DynamoDBVectorStore,
    cosine_distance,
    get_chunks_store,
    pack_embedding,
    unpack_embedding,
)
from backend.vectorstore.pgvector_store import vector_store


def _stubbed_dynamodb():
    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    sent = []
    client.meta.events.register(
        "provide-client-params.dynamodb.*",
        lambda params, model, **kw: sent.append((model.name, dict(params))),
    )
    stub = Stubber(client)
    stub.activate()
    return client, stub, sent


class MemoryDynamoTableClient:
    """In-memory DynamoDB fake supporting put_item, batch_write_item, query, scan, describe_table."""

    def __init__(self, fail_describe=False, fail_batch_put=False):
        self.tables = {}
        self.fail_describe = fail_describe
        self.fail_batch_put = fail_batch_put
        self.unprocessed_once = False

    def _table(self, name):
        return self.tables.setdefault(name, {})

    def _key(self, item):
        if "company" in item and "year" in item and "chunk_id" not in item:
            return (item["company"]["S"], item["year"]["S"])
        return (item["document_name"]["S"], item["chunk_id"]["S"])

    def describe_table(self, TableName):
        if self.fail_describe:
            raise RuntimeError("DynamoDB unreachable")
        return {"Table": {"TableName": TableName, "TableStatus": "ACTIVE"}}

    def put_item(self, TableName, Item):
        self._table(TableName)[self._key(Item)] = dict(Item)
        return {}

    def batch_write_item(self, RequestItems):
        unprocessed = {}
        for table, reqs in RequestItems.items():
            store = self._table(table)
            for idx, req in enumerate(reqs):
                if "PutRequest" in req:
                    if self.fail_batch_put:
                        raise RuntimeError("DynamoDB write throttled")
                    if self.unprocessed_once and idx == len(reqs) - 1:
                        self.unprocessed_once = False
                        unprocessed.setdefault(table, []).append(req)
                        continue
                    item = req["PutRequest"]["Item"]
                    store[self._key(item)] = dict(item)
                elif "DeleteRequest" in req:
                    store.pop(self._key(req["DeleteRequest"]["Key"]), None)
        return {"UnprocessedItems": unprocessed}

    def query(self, TableName, ExpressionAttributeValues, **kw):
        doc = ExpressionAttributeValues[":d"]["S"]
        company = ExpressionAttributeValues.get(":c", {}).get("S")
        year = ExpressionAttributeValues.get(":y", {}).get("S")
        items = [
            dict(item)
            for item in self._table(TableName).values()
            if item.get("document_name", {}).get("S") == doc
            and (company is None or item.get("company", {}).get("S") == company)
            and (year is None or item.get("year", {}).get("S") == year)
        ]
        if "Limit" in kw:
            items = items[: kw["Limit"]]
        return {"Items": items}

    def scan(self, TableName, **kw):
        values = kw.get("ExpressionAttributeValues") or {}
        c_sub = values.get(":c", {}).get("S")
        y_eq = values.get(":y", {}).get("S")
        items = []
        for item in self._table(TableName).values():
            if c_sub is not None:
                c_low = item.get("company_lower", {}).get("S", "")
                d_low = item.get("document_name_lower", {}).get("S", "")
                if c_sub not in c_low and c_sub not in d_low:
                    continue
            if y_eq is not None and item.get("year", {}).get("S") != y_eq:
                continue
            items.append(dict(item))
        return {"Items": items}


# ---------------------------------------------------------------- Metrics store

def test_save_metrics_omits_nulls_and_uses_plain_decimal_strings():
    client, stub, sent = _stubbed_dynamodb()
    stub.add_response("put_item", {})
    store = DynamoDBMetricsStore("metrics-test", client=client)

    store.save_metrics(
        "Tesla",
        2023,
        {
            "Revenue": "$96.77B",
            "Net Income": None,
            "Operating Income": "$0",
            "Cash Flow from Operating Activities": "N/A",
            "Total Assets": 106618000000,
            "Total Liabilities": "$43,009,000,000",
            "Top Risk Factors": ["Supply chain risk"],
            "Top Growth Drivers": ["Megapack growth"],
        },
    )

    ((op, params),) = sent
    assert (op, params["TableName"]) == ("PutItem", "metrics-test")
    item = params["Item"]
    assert item["company"] == {"S": "Tesla"}
    assert item["year"] == {"S": "2023"}
    assert item["revenue"] == {"N": "96770000000"}
    assert item["operating_income"] == {"N": "0"}
    assert item["total_assets"] == {"N": "106618000000"}
    assert item["total_liabilities"] == {"N": "43009000000"}
    assert "net_income" not in item
    assert "cash_flow" not in item
    assert json.loads(item["risk_factors"]["S"]) == ["Supply chain risk"]
    assert json.loads(item["growth_drivers"]["S"]) == ["Megapack growth"]
    stub.assert_no_pending_responses()


def test_get_metrics_paginates_reads_consistently_and_sorts():
    client, stub, sent = _stubbed_dynamodb()
    stub.add_response(
        "scan",
        {
            "Items": [
                {
                    "company": {"S": "Tesla"},
                    "year": {"S": "2023"},
                    "revenue": {"N": "96770000000"},
                    "risk_factors": {"S": '["EV competition"]'},
                    "growth_drivers": {"S": '["Energy storage"]'},
                    "created_at": {"S": "2026-12-01T00:00:00+00:00"},
                }
            ],
            "LastEvaluatedKey": {"company": {"S": "Tesla"}, "year": {"S": "2023"}},
        },
    )
    stub.add_response(
        "scan",
        {
            "Items": [
                {
                    "company": {"S": "Apple"},
                    "year": {"S": "2024"},
                    "revenue": {"N": "391035000000"},
                    "net_income": {"N": "93736000000"},
                    "risk_factors": {"S": '["Supply chain"]'},
                    "growth_drivers": {"S": '["Services"]'},
                    "created_at": {"S": "2026-12-02T00:00:00+00:00"},
                }
            ]
        },
    )

    store = DynamoDBMetricsStore("metrics-test", client=client)
    rows = store.get_metrics()

    assert [op for op, _ in sent] == ["Scan", "Scan"]
    assert all(p["ConsistentRead"] is True for _, p in sent)
    assert [r["company"] for r in rows] == ["Apple", "Tesla"]
    assert rows[0]["revenue"] == "391035000000"
    assert rows[0]["net_income"] == "93736000000"
    assert rows[1]["net_income"] is None
    assert rows[1]["risk_factors"] == ["EV competition"]
    stub.assert_no_pending_responses()


def test_metrics_routes_and_health_use_dynamodb_when_configured(monkeypatch):
    fake_db = MemoryDynamoTableClient()
    settings = get_settings()
    monkeypatch.setattr(settings, "DYNAMODB_METRICS_TABLE", "metrics-test")
    monkeypatch.setattr(settings, "DYNAMODB_CHUNKS_TABLE", "chunks-test")
    monkeypatch.setattr("backend.database.dynamodb_metrics.get_metrics_store",
                        lambda table: DynamoDBMetricsStore(table, client=fake_db))
    monkeypatch.setattr("backend.vectorstore.dynamodb_store.get_chunks_store",
                        lambda table: DynamoDBVectorStore(table, client=fake_db))

    save_metrics("Apple", 2024, {"Revenue": "$391.04B", "Net Income": "$93.74B"})
    save_metrics("Apple", 2024, {"Revenue": "$395.00B", "Net Income": "$95.00B"})  # overwrites same (company, year)

    api = TestClient(app)
    health = api.get("/health").json()
    assert health["database_connected"] is True

    res = api.get("/api/metrics")
    assert res.status_code == 200
    rows = res.json()
    assert len(rows) == 1
    assert rows[0]["company"] == "Apple"
    assert rows[0]["revenue"] == "395000000000"
    assert rows[0]["source"] == "database"

    fake_db.fail_describe = True
    assert api.get("/health").json()["database_connected"] is False


# ---------------------------------------------------------------- Vector store

def test_embedding_pack_and_cosine_distance():
    raw = pack_embedding([1.0, 0.0, 0.0])
    assert len(raw) == 12
    assert unpack_embedding(raw) == (1.0, 0.0, 0.0)
    assert pack_embedding("[1.0, 0.0, 0.0]") == raw

    assert cosine_distance([1.0, 0.0, 0.0], raw) == pytest.approx(0.0, abs=1e-6)
    assert cosine_distance([0.0, 1.0, 0.0], raw) == pytest.approx(1.0, abs=1e-6)
    assert cosine_distance([-1.0, 0.0, 0.0], raw) == pytest.approx(2.0, abs=1e-6)
    assert cosine_distance([0.0, 0.0, 0.0], raw) == 1.0


def test_chunks_reingestion_replaces_only_matching_document_and_retries_unprocessed():
    fake_db = MemoryDynamoTableClient()
    fake_db.unprocessed_once = True
    store = DynamoDBVectorStore("chunks-test", client=fake_db)

    def row(doc, company, year, idx, text, vec):
        return {
            "document_name": doc,
            "chunk_text": text,
            "chunk_metadata": json.dumps({"company": company, "year": year, "chunk_index": idx}),
            "embedding": json.dumps(vec),
        }

    # Write 30 chunks (crosses the 25-item BatchWriteItem boundary + triggers UnprocessedItems retry)
    first_batch = [row("tesla-2023-10k.pdf", "Tesla", "2023", i, f"chunk {i}", [1.0, 0.0]) for i in range(30)]
    assert store.insert_rows(first_batch) == 30
    assert len(fake_db.tables["chunks-test"]) == 30

    # Add a 10-Q for the same company/year and a 10-K for another year
    store.insert_rows([row("tesla-2023-10q.pdf", "Tesla", "2023", 0, "q1 text", [0.0, 1.0])])
    store.insert_rows([row("tesla-2022-10k.pdf", "Tesla", "2022", 0, "2022 text", [0.0, 1.0])])
    assert len(fake_db.tables["chunks-test"]) == 32

    # Re-ingest tesla-2023-10k.pdf with 2 chunks: old 30 chunks replaced, other 2 documents untouched
    store.insert_rows([
        row("tesla-2023-10k.pdf", "Tesla", "2023", 0, "new chunk 0", [1.0, 0.0]),
        row("tesla-2023-10k.pdf", "Tesla", "2023", 1, "new chunk 1", [0.8, 0.6]),
    ])
    assert len(fake_db.tables["chunks-test"]) == 4
    assert store.label_for("tesla-2023-10k.pdf") == ("Tesla", "2023")
    assert store.label_for("missing.pdf") is None

    # Failed write must leave existing chunks intact (new generation written before old keys deleted)
    fake_db.fail_batch_put = True
    with pytest.raises(RuntimeError):
        store.insert_rows([row("tesla-2023-10k.pdf", "Tesla", "2023", 0, "broken", [1.0, 0.0])])
    assert len(fake_db.tables["chunks-test"]) == 4


def test_similarity_search_filters_ranks_and_falls_back_when_embeddings_fail(monkeypatch):
    fake_db = MemoryDynamoTableClient()
    store = DynamoDBVectorStore("chunks-test", client=fake_db)
    store.insert_rows([
        {
            "document_name": "tesla-2023-10k.pdf",
            "chunk_text": "Energy storage revenue surged.",
            "chunk_metadata": json.dumps({"company": "Tesla, Inc.", "year": "2023", "chunk_index": 0}),
            "embedding": json.dumps([1.0, 0.0, 0.0]),
        },
        {
            "document_name": "tesla-2023-10k.pdf",
            "chunk_text": "Automotive gross margins.",
            "chunk_metadata": json.dumps({"company": "Tesla, Inc.", "year": "2023", "chunk_index": 1}),
            "embedding": json.dumps([0.6, 0.8, 0.0]),
        },
        {
            "document_name": "apple-2024-10k.pdf",
            "chunk_text": "Services reached an all-time high.",
            "chunk_metadata": json.dumps({"company": "Apple", "year": "2024", "chunk_index": 0}),
            "embedding": json.dumps([1.0, 0.0, 0.0]),
        },
    ])

    monkeypatch.setattr(
        "backend.vectorstore.dynamodb_store.get_llm_client",
        lambda: SimpleNamespace(get_embedding=lambda q: [1.0, 0.0, 0.0]),
    )
    hits = store.similarity_search("energy storage", company="tesla", year="2023", k=2)
    assert len(hits) == 2
    assert hits[0]["content"] == "Energy storage revenue surged."
    assert hits[0]["distance"] < hits[1]["distance"]
    assert all(h["company"] == "Tesla, Inc." for h in hits)

    # Embedding failure falls back to text-only scan
    def broken_embed(q):
        raise RuntimeError("Gemini 429")

    monkeypatch.setattr(
        "backend.vectorstore.dynamodb_store.get_llm_client",
        lambda: SimpleNamespace(get_embedding=broken_embed),
    )
    fallback = store.similarity_search("energy", company="apple", k=1)
    assert len(fallback) == 1
    assert fallback[0]["company"] == "Apple"


def test_chat_rag_reads_chunks_through_vector_store_dynamodb_routing(monkeypatch):
    fake_db = MemoryDynamoTableClient()
    settings = get_settings()
    monkeypatch.setattr(settings, "DYNAMODB_CHUNKS_TABLE", "chunks-test")
    monkeypatch.setattr("backend.vectorstore.dynamodb_store.get_chunks_store",
                        lambda table: DynamoDBVectorStore(table, client=fake_db))
    monkeypatch.setattr(
        "backend.vectorstore.dynamodb_store.get_llm_client",
        lambda: SimpleNamespace(get_embedding=lambda q: [1.0, 0.0]),
    )

    vector_store.insert_rows([
        {
            "document_name": "apple-2024-10k.pdf",
            "chunk_text": "Apple Services revenue grew 13% in FY2024.",
            "chunk_metadata": json.dumps({"company": "Apple", "year": "2024", "chunk_index": 3}),
            "embedding": json.dumps([1.0, 0.0]),
        }
    ])

    prompts = []

    def complete(prompt, **kw):
        prompts.append(prompt)
        return {"text": "Services grew 13%.", "provider": "gemini:test", "degraded_reason": None}

    monkeypatch.setattr("backend.routes.chat.get_llm_client", lambda: SimpleNamespace(complete=complete))

    res = TestClient(app).post("/api/chat", json={"question": "How did Services perform?", "company": "Apple", "mode": "rag"})
    assert res.status_code == 200
    body = res.json()
    assert body["answer"] == "Services grew 13%."
    assert body["sources"][0]["company"] == "Apple"
    assert body["sources"][0]["chunk_index"] == 3
    assert "Apple Services revenue grew 13% in FY2024." in prompts[0]


def test_local_mode_never_touches_dynamodb(monkeypatch):
    def no_boto(*a, **kw):
        raise AssertionError("boto3 called in local mode")

    monkeypatch.setattr(boto3, "client", no_boto)
    get_metrics_store.cache_clear()
    get_chunks_store.cache_clear()
    # With DYNAMODB_*_TABLE unset, settings must stay in local mode and never call boto3
    settings = get_settings()
    assert not settings.DYNAMODB_METRICS_TABLE
    assert not settings.DYNAMODB_CHUNKS_TABLE
    assert vector_store._dynamodb_store() is None
