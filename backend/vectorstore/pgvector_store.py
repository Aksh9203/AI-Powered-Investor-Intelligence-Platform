import json
import logging
from typing import Any, Dict, List, Optional
from sqlalchemy import text

from backend.config.settings import get_settings
from backend.llm import get_llm_client

logger = logging.getLogger("backend.vectorstore.pgvector")


class PgVectorStore:
    """
    Vector store interface backed by PostgreSQL and pgvector,
    operating directly on the document_embeddings table.
    """

    def __init__(self):
        pass

    def _dynamodb_store(self):
        table = get_settings().DYNAMODB_CHUNKS_TABLE
        if not table:
            return None
        from backend.vectorstore.dynamodb_store import get_chunks_store
        return get_chunks_store(table)

    def _get_engine(self):
        try:
            from backend.database.postgres_sql import get_engine
            return get_engine()
        except Exception as exc:
            logger.warning(f"Could not initialize database engine: {exc}")
            return None

    def add_chunks(
        self,
        chunks: List[Dict[str, Any]],
        document_name: Optional[str] = None
    ) -> int:
        """
        Embeds and stores document text chunks into the document_embeddings table.

        All-or-nothing: an embedding or database failure raises and stores no rows,
        so the return value is always the number of rows committed.
        """
        return self.insert_rows(self.embed_chunks(chunks, document_name))

    def embed_chunks(
        self,
        chunks: List[Dict[str, Any]],
        document_name: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """
        Embeds each non-empty chunk with Gemini. Returns JSON-safe document_embeddings rows;
        an embedding failure raises.
        """
        rows = []
        for chunk in chunks:
            content = chunk.get("content", "")
            if not content.strip():
                continue

            embedding = get_llm_client().get_embedding(content)

            doc_name = document_name or chunk.get("document_id") or chunk.get("company", "document")
            metadata = chunk.get("metadata", {})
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
                # pgvector literal '[0.1, 0.2, ...]'
                "embedding": "[" + ",".join(str(f) for f in embedding) + "]"
            })
        return rows

    def insert_rows(self, rows: List[Dict[str, str]]) -> int:
        """
        Inserts rows from embed_chunks in one transaction, without calling Gemini. The same
        transaction first deletes the stored chunks with the same document name, company and year,
        so re-ingesting a file replaces it while a 10-Q for the same year leaves the 10-K alone.
        All-or-nothing: returns the number of rows committed.
        """
        if not rows:
            return 0

        dynamo = self._dynamodb_store()
        if dynamo is not None:
            return dynamo.insert_rows(rows)

        engine = self._get_engine()
        if not engine:
            raise RuntimeError("Database unavailable: could not store document chunks")

        insert_query = text("""
        INSERT INTO document_embeddings (
            document_name, chunk_text, chunk_metadata, embedding
        )
        VALUES (
            :document_name, :chunk_text, :chunk_metadata, :embedding
        )
        """)
        # Exact match: an ILIKE here could delete another company's chunks.
        delete_query = text("""
        DELETE FROM document_embeddings
        WHERE document_name = :document_name
          AND chunk_metadata->>'company' = :company AND chunk_metadata->>'year' = :year
        """)
        replaced = sorted({(r["document_name"], m["company"], str(m["year"]))
                           for r, m in ((r, json.loads(r["chunk_metadata"])) for r in rows)
                           if m.get("company") and m.get("year")})

        with engine.begin() as conn:
            for document_name, company, year in replaced:
                # Concurrent ingests of one filing take turns; otherwise neither delete sees the other's rows.
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                             {"key": f"chunks|{document_name}|{company}|{year}"})
                conn.execute(delete_query, {"document_name": document_name, "company": company, "year": year})
            for params in rows:
                conn.execute(insert_query, params)

        logger.info(f"Saved {len(rows)} chunks to document_embeddings.")
        return len(rows)

    def label_for(self, document_name: str) -> Optional[tuple]:
        """The (company, year) this document's chunks were saved under, or None if none are stored."""
        dynamo = self._dynamodb_store()
        if dynamo is not None:
            return dynamo.label_for(document_name)

        with self._get_engine().connect() as conn:
            row = conn.execute(text("SELECT chunk_metadata->>'company', chunk_metadata->>'year' "
                                    "FROM document_embeddings WHERE document_name = :name LIMIT 1"),
                               {"name": document_name}).first()
        return tuple(row) if row else None

    def similarity_search(
        self,
        query: str,
        company: Optional[str] = None,
        year: Optional[str] = None,
        k: int = 4
    ) -> List[Dict[str, Any]]:
        """
        Performs cosine similarity search using pgvector (<=> operator)
        on document_embeddings, or DynamoDB + Python cosine search when DYNAMODB_CHUNKS_TABLE is set.
        Raises RuntimeError when no search can run at all.
        """
        dynamo = self._dynamodb_store()
        if dynamo is not None:
            return dynamo.similarity_search(query=query, company=company, year=year, k=k)

        engine = self._get_engine()
        if not engine:
            raise RuntimeError("Database engine unavailable for similarity search.")

        try:
            query_embedding = get_llm_client().get_embedding(query)
            embedding_str = "[" + ",".join(str(f) for f in query_embedding) + "]"

            # Search with pgvector cosine distance
            search_query = text("""
            SELECT id, document_name, chunk_text, chunk_metadata,
                   (embedding <=> :embedding) AS distance
            FROM document_embeddings
            WHERE (:company IS NULL 
                   OR chunk_metadata->>'company' ILIKE :company_filter 
                   OR document_name ILIKE :company_filter)
              AND (:year IS NULL 
                   OR chunk_metadata->>'year' = :year_filter)
            ORDER BY embedding <=> :embedding
            LIMIT :limit
            """)

            company_filter = f"%{company}%" if company else None
            year_filter = str(year) if year else None

            with engine.connect() as conn:
                results = conn.execute(
                    search_query,
                    {
                        "embedding": embedding_str,
                        "company": company,
                        "company_filter": company_filter,
                        "year": year,
                        "year_filter": year_filter,
                        "limit": k
                    }
                )

                rows = []
                for r in results:
                    mapping = dict(r._mapping)
                    meta = mapping.get("chunk_metadata")
                    if isinstance(meta, str):
                        try:
                            meta = json.loads(meta)
                        except Exception:
                            meta = {}
                    meta = meta or {}

                    rows.append({
                        "id": mapping.get("id"),
                        "document_name": mapping.get("document_name"),
                        "content": mapping.get("chunk_text"),
                        "company": meta.get("company", company or "Unknown"),
                        "year": meta.get("year", year or "Unknown"),
                        "chunk_index": meta.get("chunk_index", 0),
                        "distance": float(mapping.get("distance", 0.0)) if mapping.get("distance") is not None else None,
                        "metadata": meta
                    })
                return rows

        except Exception as exc:
            logger.warning(f"pgvector similarity search failed: {exc}. Trying fallback text search.")
            # Fallback text search if vector index/extension is not yet populated
            try:
                fallback_query = text("""
                SELECT id, document_name, chunk_text, chunk_metadata
                FROM document_embeddings
                WHERE (:company IS NULL
                       OR chunk_metadata->>'company' ILIKE :company_filter
                       OR document_name ILIKE :company_filter)
                  AND (:year IS NULL
                       OR chunk_metadata->>'year' = :year_filter)
                LIMIT :limit
                """)
                with engine.connect() as conn:
                    results = conn.execute(
                        fallback_query,
                        {
                            "company": company,
                            "company_filter": f"%{company}%" if company else None,
                            "year": year,
                            "year_filter": str(year) if year else None,
                            "limit": k
                        }
                    )
                    rows = []
                    for r in results:
                        mapping = dict(r._mapping)
                        meta = mapping.get("chunk_metadata") or {}
                        if isinstance(meta, str):
                            try:
                                meta = json.loads(meta)
                            except Exception:
                                meta = {}
                        rows.append({
                            "id": mapping.get("id"),
                            "document_name": mapping.get("document_name"),
                            "content": mapping.get("chunk_text"),
                            "company": meta.get("company", company or "Unknown"),
                            "year": meta.get("year", year or "Unknown"),
                            "chunk_index": meta.get("chunk_index", 0),
                            "metadata": meta
                        })
                    return rows
            except Exception as fb_exc:
                logger.error(f"Fallback search also failed: {fb_exc}")
                raise RuntimeError("Vector and text search both failed.") from fb_exc


vector_store = PgVectorStore()
