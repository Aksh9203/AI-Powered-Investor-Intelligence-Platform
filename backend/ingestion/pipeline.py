"""Ingestion steps shared by the local background task and the AWS Lambda handlers.

Parse is document_parser.parse_document_bytes, embedding is vector_store.embed_chunks and saving is
vector_store.insert_rows plus save_metrics; the pieces with their own logic live here.
"""
from typing import Any, Dict

from backend.ingestion.document_parser import resolve_company_and_year
from backend.rag.chunker import chunker
from backend.rag.kpi_extractor import kpi_extractor


def extract_kpis(full_text: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extracts KPIs first: the LLM's company and year label the chunks and the metrics row.
    Returns the KPIs with the resolved company and the year as a string.
    """
    kpis = kpi_extractor.extract_kpis(document_text=full_text, company_hint=meta["company"], year_hint=meta["year"])
    company, year = resolve_company_and_year(kpis.get("company"), kpis.get("year"), meta)
    return dict(kpis, company=company, year=str(year))


def chunk(full_text: str, kpis: Dict[str, Any], document_id: str):
    return chunker.chunk_text(text=full_text, company=kpis["company"], year=kpis["year"], document_id=document_id)


def failure_reason(exc: Exception) -> str:
    """Driver errors can span many lines (SQL, parameters); clients get the first one."""
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200]
