"""A failed ingestion step fails the task; nothing reports success or saves placeholder data."""
import json
import pytest
from sqlalchemy import text

from ingestion_support import (GOOD_KPIS, KX, PG, SM, VS, FakeEngine, db_down, fake_llm, make_pdf, pg,  # noqa: F401
                               run_pipeline, stored)

CHUNKS = [{"content": "Revenue grew 19%.", "company": "Tesla", "year": "2023"},
          {"content": "Gross margin fell.", "company": "Tesla", "year": "2023"}]


def test_kpi_extraction_raises_when_llm_fails(fake_llm):
    fake_llm(fail_generate=True)
    with pytest.raises(RuntimeError):
        KX.kpi_extractor.extract_kpis("Tesla revenue was $96.77B")


def test_kpi_extraction_raises_on_invalid_json(fake_llm):
    fake_llm(raw="Sorry, I can't help with that.")
    with pytest.raises(ValueError):
        KX.kpi_extractor.extract_kpis("Tesla revenue was $96.77B")


@pytest.fixture
def scripted_gemini(monkeypatch):
    """The real Gemini client and SDK behind KPI extraction, answering with scripted replies."""
    from backend.llm import gemini_client
    from llm_fakes import ScriptedGemini

    def install(*replies):
        gemini = ScriptedGemini(*replies)
        monkeypatch.setattr(gemini_client, "_client", gemini.client)
        return gemini
    return install


def test_kpi_extraction_bounds_thinking_and_leaves_room_for_the_json(scripted_gemini):
    from llm_fakes import gemini_reply
    gemini = scripted_gemini(gemini_reply({"text": json.dumps(GOOD_KPIS)}))
    assert KX.kpi_extractor.extract_kpis("Tesla revenue was $96.77B")["revenue"] == GOOD_KPIS["revenue"]
    config = gemini.requests[0]["generationConfig"]
    thinking = config["thinkingConfig"]
    budget = thinking.get("thinkingBudget", thinking.get("thinking_budget"))  # google-genai 3.6 sends snake_case here
    # Gemini 2.5 counts thinking tokens against maxOutputTokens: the budget must leave room for the answer.
    assert config["maxOutputTokens"] - budget >= 4096


def test_kpi_extraction_cut_off_at_the_token_limit_says_so(scripted_gemini):
    from llm_fakes import gemini_reply
    scripted_gemini(gemini_reply({"text": '{"company": "Tesla", "revenue": 967'}, finish="MAX_TOKENS"))
    with pytest.raises(ValueError, match="cut off"):
        KX.kpi_extractor.extract_kpis("Tesla revenue was $96.77B")


def test_kpi_failure_fails_task_and_saves_no_metrics(fake_llm, stored, monkeypatch):
    fake_llm(fail_generate=True)
    events = run_pipeline(monkeypatch)
    assert events[-1][0] == "failed"
    assert stored["metrics"] == []


def test_save_metrics_error_fails_task(fake_llm, stored, monkeypatch):
    fake_llm()

    def broken(company, year, metrics):
        raise RuntimeError("relation financial_metrics does not exist")
    monkeypatch.setattr(SM, "save_metrics", broken)
    status, message = run_pipeline(monkeypatch)[-1]
    assert status == "failed"
    assert "financial_metrics" in message


def test_db_down_fails_task(db_down, fake_llm, monkeypatch):
    fake_llm()
    assert run_pipeline(monkeypatch)[-1][0] == "failed"


def test_textless_pdf_fails_before_any_llm_call(db_down, fake_llm, monkeypatch):
    llm = fake_llm()
    status, message = run_pipeline(monkeypatch, make_pdf(body=""))[-1]
    assert (status, llm.generate_calls) == ("failed", 0)
    assert "text" in message.lower()


def test_all_embeddings_failing_fails_task(fake_llm, monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(PG, "get_engine", lambda: engine)
    monkeypatch.setattr(SM, "get_engine", lambda: engine)
    fake_llm(fail_embed=True)
    assert run_pipeline(monkeypatch)[-1][0] == "failed"


def test_add_chunks_raises_on_db_error_and_commits_nothing(fake_llm, monkeypatch):
    engine = FakeEngine(fail_on=4)  # the second INSERT, after the lock and the DELETE
    monkeypatch.setattr(PG, "get_engine", lambda: engine)
    fake_llm()
    with pytest.raises(Exception):
        VS.vector_store.add_chunks(CHUNKS, document_name="tesla-2023.pdf")
    assert engine.committed == []


def test_add_chunks_raises_when_db_unavailable(db_down, fake_llm):
    fake_llm()
    with pytest.raises(Exception):
        VS.vector_store.add_chunks(CHUNKS, document_name="tesla-2023.pdf")


# ---------------------------------------------------------------- against a real Postgres

def test_pg_add_chunks_count_matches_rows_committed(pg, fake_llm):
    fake_llm()
    bad = [CHUNKS[0], {"content": "Gross margin\x00 fell.", "company": "Tesla", "year": "2023"}]
    with pytest.raises(Exception):
        VS.vector_store.add_chunks(bad, document_name="tesla-2023.pdf")
    assert VS.vector_store.add_chunks(CHUNKS, document_name="tesla-2023.pdf") == 2
    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM document_embeddings")).scalar() == 2


def test_pg_all_embeddings_failing_fails_task(pg, fake_llm, monkeypatch):
    fake_llm(fail_embed=True)
    assert run_pipeline(monkeypatch)[-1][0] == "failed"
    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM document_embeddings")).scalar() == 0


def test_pg_kpi_failure_keeps_earlier_good_row_latest(pg, fake_llm, monkeypatch):
    SM.save_metrics("Tesla", 2023, GOOD_KPIS)
    fake_llm(fail_generate=True)
    events = run_pipeline(monkeypatch)
    from backend.database.metrics import get_metrics
    latest = [r for r in get_metrics() if r["company"] == "Tesla" and r["year"] == "2023"][0]
    assert (events[-1][0], float(latest["revenue"])) == ("failed", 96773000000.0)


def test_kpi_prompt_includes_text_past_15000_chars(monkeypatch):
    sent = {}

    class Recorder:
        def complete(self, prompt, system_prompt=None, **kw):
            sent.update(prompt=prompt, system_prompt=system_prompt)
            return {"text": json.dumps(GOOD_KPIS), "degraded_reason": None, "provider": "fake"}

    monkeypatch.setattr(KX, "get_llm_client", lambda: Recorder())
    KX.kpi_extractor.extract_kpis("a" * 20000 + "MARKER_REVENUE")
    assert "MARKER_REVENUE" in sent["prompt"]
    assert "try your best to estimate" not in sent["system_prompt"] and "Never estimate" in sent["system_prompt"]
