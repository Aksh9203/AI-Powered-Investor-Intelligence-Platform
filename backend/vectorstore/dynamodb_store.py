"""AWS-mode document chunk and vector store backed by Amazon DynamoDB.

Key schema: PK = document_name (S), SK = chunk_id (S).
Embeddings are stored as little-endian IEEE 754 float32 binary blobs (6 KB per 1536-dim vector).
Cosine distance is computed in Python over matching chunks, keeping AWS storage at ~$0/month
for personal and portfolio workloads (dozens of filings / a few thousand chunks).
"""
from datetime import datetime, timezone
from functools import cache
import json
import logging
import math
import struct
import time
from typing import Any, Dict, List, Optional, Sequence
import uuid

from backend.database.dynamodb_client import create_dynamodb_client
from backend.llm import get_llm_client

try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy ships with yfinance, pure-Python fallback if absent
    _np = None

logger = logging.getLogger("backend.vectorstore.dynamodb")

BATCH_SIZE = 25  # DynamoDB BatchWriteItem limit
MAX_BATCH_RETRIES = 6


def pack_embedding(embedding: Any) -> bytes:
    """Packs a float sequence or pgvector string literal ('[0.1,0.2,...]') into float32 bytes."""
    if isinstance(embedding, (bytes, bytearray, memoryview)):
        return bytes(embedding)
    if isinstance(embedding, str):
        values = json.loads(embedding)
    else:
        values = list(embedding)
    return struct.pack(f"<{len(values)}f", *(float(v) for v in values))


def unpack_embedding(raw: bytes) -> Sequence[float]:
    """Unpacks float32 bytes back into floats."""
    count = len(raw) // 4
    return struct.unpack(f"<{count}f", raw)


def cosine_distance(query_vec: Sequence[float], raw_embedding: bytes) -> float:
    """Cosine distance (1 - cosine_similarity), matching pgvector's <=> operator."""
    if _np is not None:
        q = _np.asarray(query_vec, dtype=_np.float32)
        v = _np.frombuffer(raw_embedding, dtype="<f4")
        if q.shape != v.shape or q.size == 0:
            return 1.0
        denom = float(_np.linalg.norm(q) * _np.linalg.norm(v))
        if denom == 0.0:
            return 1.0
        sim = float(_np.dot(q, v) / denom)
        return max(0.0, min(2.0, 1.0 - sim))

    v = unpack_embedding(raw_embedding)
    if len(v) != len(query_vec) or not v:
        return 1.0
    dot = sum(a * b for a, b in zip(query_vec, v))
    norm_q = math.sqrt(sum(a * a for a in query_vec))
    norm_v = math.sqrt(sum(b * b for b in v))
    if norm_q == 0.0 or norm_v == 0.0:
        return 1.0
    return max(0.0, min(2.0, 1.0 - (dot / (norm_q * norm_v))))


def _parse_metadata(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


class DynamoDBVectorStore:
    """Vector store interface backed by DynamoDB, matching PgVectorStore's public contract."""

    def __init__(self, table: str, client=None):
        self.table = table
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = create_dynamodb_client()
        return self._client

    def check_connection(self) -> bool:
        """Checks that the DynamoDB chunks table is reachable."""
        self.client.describe_table(TableName=self.table)
        return True

    def _batch_write(self, requests: List[Dict[str, Any]]) -> None:
        """Writes or deletes items in batches of 25, retrying UnprocessedItems with backoff."""
        for start in range(0, len(requests), BATCH_SIZE):
            pending = requests[start : start + BATCH_SIZE]
            for attempt in range(MAX_BATCH_RETRIES):
                response = self.client.batch_write_item(RequestItems={self.table: pending})
                pending = response.get("UnprocessedItems", {}).get(self.table, [])
                if not pending:
                    break
                time.sleep(min(0.05 * (2 ** attempt), 1.0))
            if pending:
                raise RuntimeError(f"DynamoDB left {len(pending)} chunk writes unprocessed after retries")

    def _existing_keys(self, document_name: str, company: str, year: str) -> List[Dict[str, Any]]:
        """Keys of stored chunks matching (document_name, company, year) exactly."""
        keys: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "TableName": self.table,
            "KeyConditionExpression": "document_name = :d",
            "FilterExpression": "#company = :c AND #year = :y",
            "ExpressionAttributeNames": {"#company": "company", "#year": "year"},
            "ExpressionAttributeValues": {
                ":d": {"S": document_name},
                ":c": {"S": company},
                ":y": {"S": year},
            },
            "ProjectionExpression": "document_name, chunk_id",
            "ConsistentRead": True,
        }
        while True:
            response = self.client.query(**kwargs)
            for item in response.get("Items", []):
                keys.append({"document_name": item["document_name"], "chunk_id": item["chunk_id"]})
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return keys

    def embed_chunks(
        self,
        chunks: List[Dict[str, Any]],
        document_name: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        """Embeds each non-empty chunk with Gemini into the same JSON-safe row format as PgVectorStore."""
        rows = []
        for chunk in chunks:
            content = chunk.get("content", "")
            if not content.strip():
                continue

            embedding = get_llm_client().get_embedding(content)
            doc_name = document_name or chunk.get("document_id") or chunk.get("company", "document")
            metadata = dict(chunk.get("metadata", {}))
            if "company" not in metadata and chunk.get("company"):
                metadata["company"] = chunk.get("company")
            if "year" not in metadata and chunk.get("year"):
                metadata["year"] = chunk.get("year")
            if "chunk_index" not in metadata and chunk.get("chunk_index") is not None:
                metadata["chunk_index"] = chunk.get("chunk_index")

            rows.append({
                "document_name": str(doc_name),
                "chunk_text": content,
                "chunk_metadata": json.dumps(metadata),
                "embedding": "[" + ",".join(str(f) for f in embedding) + "]",
            })
        return rows

    def add_chunks(
        self,
        chunks: List[Dict[str, Any]],
        document_name: Optional[str] = None,
    ) -> int:
        """Embeds and stores chunks into DynamoDB."""
        return self.insert_rows(self.embed_chunks(chunks, document_name))

    def insert_rows(self, rows: List[Dict[str, Any]]) -> int:
        """
        Writes embedded rows to DynamoDB, replacing prior chunks for the same (document_name, company, year).
        Writes the new generation before deleting the old keys so a mid-write failure never drops existing chunks.
        """
        if not rows:
            return 0

        parsed_rows = [(r, _parse_metadata(r.get("chunk_metadata"))) for r in rows]
        replaced = sorted({
            (str(r["document_name"]), str(m["company"]), str(m["year"]))
            for r, m in parsed_rows
            if m.get("company") and m.get("year")
        })

        old_keys: List[Dict[str, Any]] = []
        for doc_name, company, year in replaced:
            old_keys.extend(self._existing_keys(doc_name, company, year))

        batch_id = uuid.uuid4().hex[:12]
        now_iso = datetime.now(timezone.utc).isoformat()
        put_requests: List[Dict[str, Any]] = []
        for idx, (row, meta) in enumerate(parsed_rows):
            doc_name = str(row["document_name"])
            item: Dict[str, Any] = {
                "document_name": {"S": doc_name},
                "chunk_id": {"S": f"{batch_id}#{idx:06d}"},
                "document_name_lower": {"S": doc_name.lower()},
                "chunk_text": {"S": str(row["chunk_text"])},
                "chunk_metadata": {"S": json.dumps(meta)},
                "embedding": {"B": pack_embedding(row["embedding"])},
                "chunk_index": {"N": str(int(meta.get("chunk_index", idx)))},
                "created_at": {"S": now_iso},
            }
            if meta.get("company"):
                company = str(meta["company"])
                item["company"] = {"S": company}
                item["company_lower"] = {"S": company.lower()}
            if meta.get("year") is not None:
                item["year"] = {"S": str(meta["year"])}
            put_requests.append({"PutRequest": {"Item": item}})

        self._batch_write(put_requests)

        if old_keys:
            delete_requests = [{"DeleteRequest": {"Key": key}} for key in old_keys]
            self._batch_write(delete_requests)

        logger.info(f"Saved {len(rows)} chunks to DynamoDB table {self.table}.")
        return len(rows)

    def label_for(self, document_name: str) -> Optional[tuple]:
        """The (company, year) this document's chunks were saved under, or None if none are stored."""
        response = self.client.query(
            TableName=self.table,
            KeyConditionExpression="document_name = :d",
            ExpressionAttributeNames={"#company": "company", "#year": "year"},
            ExpressionAttributeValues={":d": {"S": document_name}},
            ProjectionExpression="#company, #year",
            Limit=1,
            ConsistentRead=True,
        )
        items = response.get("Items", [])
        if not items:
            return None
        item = items[0]
        return (
            item["company"]["S"] if "company" in item else None,
            item["year"]["S"] if "year" in item else None,
        )

    def _scan_matching(
        self,
        company: Optional[str],
        year: Optional[str],
        include_embedding: bool,
        max_items: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        projection = "document_name, chunk_id, chunk_text, chunk_metadata"
        if include_embedding:
            projection += ", embedding"

        filters: List[str] = []
        names: Dict[str, str] = {}
        values: Dict[str, Any] = {}
        if company:
            filters.append("(contains(company_lower, :c) OR contains(document_name_lower, :c))")
            values[":c"] = {"S": company.lower()}
        if year:
            filters.append("#year = :y")
            names["#year"] = "year"
            values[":y"] = {"S": str(year)}

        kwargs: Dict[str, Any] = {"TableName": self.table, "ProjectionExpression": projection}
        if filters:
            kwargs["FilterExpression"] = " AND ".join(filters)
            kwargs["ExpressionAttributeValues"] = values
            if names:
                kwargs["ExpressionAttributeNames"] = names

        items: List[Dict[str, Any]] = []
        while True:
            response = self.client.scan(**kwargs)
            items.extend(response.get("Items", []))
            if max_items is not None and len(items) >= max_items:
                return items[:max_items]
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    @staticmethod
    def _format_row(
        item: Dict[str, Any],
        company: Optional[str],
        year: Optional[str],
        distance: Optional[float] = None,
    ) -> Dict[str, Any]:
        meta = _parse_metadata(item["chunk_metadata"]["S"] if "chunk_metadata" in item else None)
        row: Dict[str, Any] = {
            "id": item["chunk_id"]["S"],
            "document_name": item["document_name"]["S"],
            "content": item["chunk_text"]["S"],
            "company": meta.get("company", company or "Unknown"),
            "year": meta.get("year", year or "Unknown"),
            "chunk_index": meta.get("chunk_index", 0),
            "metadata": meta,
        }
        if distance is not None:
            row["distance"] = distance
        return row

    def similarity_search(
        self,
        query: str,
        company: Optional[str] = None,
        year: Optional[str] = None,
        k: int = 4,
    ) -> List[Dict[str, Any]]:
        """
        Cosine similarity search over DynamoDB chunk items in Python, with text-only fallback
        when embeddings fail (matching PgVectorStore's contract).
        """
        try:
            query_embedding = get_llm_client().get_embedding(query)
            items = self._scan_matching(company=company, year=year, include_embedding=True)
            scored = []
            for item in items:
                raw = item.get("embedding", {}).get("B")
                if not raw:
                    continue
                dist = cosine_distance(query_embedding, raw)
                scored.append((dist, item))
            scored.sort(key=lambda pair: pair[0])
            return [self._format_row(item, company, year, distance=dist) for dist, item in scored[:k]]
        except Exception as exc:
            logger.warning(f"DynamoDB similarity search failed: {exc}. Trying fallback text search.")
            try:
                items = self._scan_matching(company=company, year=year, include_embedding=False, max_items=k)
                return [self._format_row(item, company, year) for item in items[:k]]
            except Exception as fb_exc:
                logger.error(f"Fallback search also failed: {fb_exc}")
                raise RuntimeError("Vector and text search both failed.") from fb_exc


@cache
def get_chunks_store(table: str) -> DynamoDBVectorStore:
    """Cached DynamoDB chunks store per table name so boto3 connections are reused."""
    return DynamoDBVectorStore(table)
