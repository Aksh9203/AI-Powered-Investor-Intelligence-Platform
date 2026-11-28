"""Ingesting the same file again replaces its chunks instead of adding copies; other documents are untouched."""
from sqlalchemy import text

from ingestion_support import VS, fake_llm, pg, run_pipeline  # noqa: F401


def stored_rows(engine):
    """Chunk counts by (company, year), plus metrics row counts under ("metrics", company, year)."""
    with engine.connect() as c:
        chunks = c.execute(text("SELECT chunk_metadata->>'company', chunk_metadata->>'year', count(*) "
                                "FROM document_embeddings GROUP BY 1, 2")).all()
        metrics = c.execute(text("SELECT company, year, count(*) FROM financial_metrics GROUP BY 1, 2")).all()
    return {**{(co, yr): n for co, yr, n in chunks}, **{("metrics", co, yr): n for co, yr, n in metrics}}


def test_pg_reingesting_a_file_replaces_its_chunks(pg, fake_llm, monkeypatch):
    fake_llm()
    VS.vector_store.add_chunks([{"content": "FY2022 revenue was $81.46B.", "company": "Tesla", "year": "2022"}],
                               document_name="tesla-2022-10k.pdf")

    assert run_pipeline(monkeypatch)[-1][0] == "completed"
    once = stored_rows(pg)
    assert run_pipeline(monkeypatch)[-1][0] == "completed"

    again = stored_rows(pg)
    assert again[("Tesla", "2023")] == once[("Tesla", "2023")] >= 1
    assert again[("metrics", "Tesla", "2023")] == 2  # metrics keep history; reads use the newest row
    assert once[("Tesla", "2022")] == 1  # another year of the same company is untouched



def test_pg_label_for_names_the_company_and_year_a_file_was_saved_under(pg, fake_llm):
    fake_llm()
    VS.vector_store.add_chunks([{"content": "Revenue grew.", "company": "Target", "year": 2024}],
                               document_name="TGT_2025_10k.htm")
    assert VS.vector_store.label_for("TGT_2025_10k.htm") == ("Target", "2024")
    assert VS.vector_store.label_for("TGT_2024_10k.htm") is None


def test_pg_a_different_document_for_the_same_year_keeps_the_10k(pg, fake_llm, monkeypatch):
    fake_llm()
    assert run_pipeline(monkeypatch)[-1][0] == "completed"  # tesla-2023-10k.pdf
    tenk = stored_rows(pg)
    assert run_pipeline(monkeypatch, filename="tesla-2023-q1-10q.pdf")[-1][0] == "completed"

    with pg.connect() as c:
        names = {r[0] for r in c.execute(text("SELECT DISTINCT document_name FROM document_embeddings"))}
        metrics = c.execute(text("SELECT count(*) FROM financial_metrics")).scalar()
    assert names == {"tesla-2023-10k.pdf", "tesla-2023-q1-10q.pdf"}
    assert metrics == 2, "the 10-K's metrics row must not be deleted; reads show the newest row"
    assert tenk[("Tesla", "2023")] >= 1
