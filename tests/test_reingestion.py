"""Ingesting a company's filing for a year again replaces that year's chunks and metrics instead of adding copies."""
from sqlalchemy import text

from ingestion_support import VS, fake_llm, pg, run_pipeline  # noqa: F401


def stored_rows(engine):
    """Chunk counts by (company, year), plus metrics row counts under ("metrics", company, year)."""
    with engine.connect() as c:
        chunks = c.execute(text("SELECT chunk_metadata->>'company', chunk_metadata->>'year', count(*) "
                                "FROM document_embeddings GROUP BY 1, 2")).all()
        metrics = c.execute(text("SELECT company, year, count(*) FROM financial_metrics GROUP BY 1, 2")).all()
    return {**{(co, yr): n for co, yr, n in chunks}, **{("metrics", co, yr): n for co, yr, n in metrics}}


def test_pg_reingesting_a_filing_replaces_its_chunks_and_metrics(pg, fake_llm, monkeypatch):
    fake_llm()
    VS.vector_store.add_chunks([{"content": "FY2022 revenue was $81.46B.", "company": "Tesla", "year": "2022"}],
                               document_name="tesla-2022-10k.pdf")

    assert run_pipeline(monkeypatch)[-1][0] == "completed"
    once = stored_rows(pg)
    assert run_pipeline(monkeypatch)[-1][0] == "completed"

    assert stored_rows(pg) == once
    assert once[("Tesla", "2023")] >= 1 and once[("metrics", "Tesla", "2023")] == 1
    assert once[("Tesla", "2022")] == 1  # another year of the same company is untouched
