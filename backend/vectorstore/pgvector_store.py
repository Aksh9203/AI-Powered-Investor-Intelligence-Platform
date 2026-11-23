import json
import logging
from typing import Any, Dict, List, Optional
from sqlalchemy import text

from backend.llm import get_llm_client

logger = logging.getLogger("backend.vectorstore.pgvector")


class PgVectorStore:
    """
    Vector store interface backed by PostgreSQL and pgvector,
    operating directly on the document_embeddings table.
    """

    def __init__(self):
        pass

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
        """
        if not chunks:
            return 0

        engine = self._get_engine()
        if not engine:
            logger.warning("Database engine unavailable. Skipping vector storage.")
            return 0

        insert_query = text("""
        INSERT INTO document_embeddings (
            document_name, chunk_text, chunk_metadata, embedding
        )
        VALUES (
            :document_name, :chunk_text, :chunk_metadata, :embedding
        )
        """)

        inserted_count = 0
        try:
            with engine.begin() as conn:
                for chunk in chunks:
                    content = chunk.get("content", "")
                    if not content.strip():
                        continue

                    # Generate dense vector embedding via configured provider (Gemini or Bedrock)
                    try:
                        embedding = get_llm_client().get_embedding(content)
                        # Format as pgvector vector string '[0.1, 0.2, ...]'
                        embedding_str = "[" + ",".join(str(f) for f in embedding) + "]"
                    except Exception as exc:
                        logger.warning(f"Could not generate vector embedding for chunk: {exc}")
                        embedding_str = None

                    doc_name = document_name or chunk.get("document_id") or chunk.get("company", "document")
                    metadata = chunk.get("metadata", {})
                    if "company" not in metadata and chunk.get("company"):
                        metadata["company"] = chunk.get("company")
                    if "year" not in metadata and chunk.get("year"):
                        metadata["year"] = chunk.get("year")
                    if "chunk_index" not in metadata and chunk.get("chunk_index") is not None:
                        metadata["chunk_index"] = chunk.get("chunk_index")

                    params = {
                        "document_name": str(doc_name),
                        "chunk_text": content,
                        "chunk_metadata": json.dumps(metadata),
                        "embedding": embedding_str
                    }

                    conn.execute(insert_query, params)
                    inserted_count += 1

            logger.info(f"Saved {inserted_count} chunks to document_embeddings.")
            return inserted_count

        except Exception as exc:
            logger.error(f"Failed to add chunks to pgvector store: {exc}")
            return inserted_count

    def similarity_search(
        self,
        query: str,
        company: Optional[str] = None,
        year: Optional[str] = None,
        k: int = 4
    ) -> List[Dict[str, Any]]:
        """
        Performs cosine similarity search using pgvector (<=> operator)
        on document_embeddings. Raises RuntimeError when no search can run at all.
        """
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
