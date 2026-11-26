"""Saved company and year: LLM value when well-formed, else filename, else header text."""
import pytest

from backend.ingestion.document_parser import DocumentParser
from ingestion_support import GOOD_KPIS, fake_llm, make_pdf, pg, run_pipeline, stored  # noqa: F401


def test_filename_company_wins_over_header_mention():
    company, _ = DocumentParser._detect_company_and_year(
        "microsoft-2023-10k.pdf", "MICROSOFT CORPORATION ... we compete with Apple, Google and Amazon")
    assert company == "Microsoft"


def test_company_detection_uses_whole_words():
    company, _ = DocumentParser._detect_company_and_year(
        "ford-2023-10k.pdf", "Ford Motor Company. Prices of steel, aluminum and other metals rose.")
    assert company != "Meta"


def test_year_read_from_underscored_filename():
    _, year = DocumentParser._detect_company_and_year("tesla_2022_10k.pdf", "Filed with the SEC in January 2024")
    assert year == "2022"


def test_cover_page_act_of_1934_is_not_the_year():
    _, year = DocumentParser._detect_company_and_year(
        "annual-report.pdf", "PURSUANT TO SECTION 13 OF THE SECURITIES EXCHANGE ACT OF 1934 "
                             "For the fiscal year ended September 28, 2024")
    assert year == "2024"


def test_llm_extracted_company_is_saved_and_labels_chunks(fake_llm, stored, monkeypatch):
    fake_llm(kpis=dict(GOOD_KPIS, company="Ford Motor Company"))
    run_pipeline(monkeypatch, make_pdf("Ford Motor Company Form 10-K 2023"), "annual-report-2023.pdf")
    assert stored["metrics"][0]["company"] == "Ford Motor Company"
    assert {c["company"] for c in stored["chunks"]} == {"Ford Motor Company"}


@pytest.mark.parametrize("llm_company", [None, "", "Unknown", "Company Name"])
def test_placeholder_llm_company_falls_back_to_filename(fake_llm, stored, monkeypatch, llm_company):
    fake_llm(kpis=dict(GOOD_KPIS, company=llm_company))
    run_pipeline(monkeypatch, filename="tesla-2023-10k.pdf")
    assert stored["metrics"][0]["company"] == "Tesla"


def test_unknown_company_fails_instead_of_saving_a_placeholder(fake_llm, stored, monkeypatch):
    fake_llm(kpis=dict(GOOD_KPIS, company=None))
    events = run_pipeline(monkeypatch, make_pdf("Annual report on Form 10-K 2023"), "annual-report-2023.pdf")
    assert events[-1][0] == "failed"
    assert stored["metrics"] == []


@pytest.mark.parametrize("llm_year, filename, expected", [
    ("2023-24", "tesla-2023-10k.pdf", {2023, 2024}),
    ("FY2022", "tesla-10k.pdf", {2022}),
    ("Unknown", "tesla-2021-10k.pdf", {2021}),
    (None, "tesla_2020_10k.pdf", {2020}),
])
def test_saved_year_is_a_real_year(fake_llm, stored, monkeypatch, llm_year, filename, expected):
    fake_llm(kpis=dict(GOOD_KPIS, year=llm_year))
    run_pipeline(monkeypatch, make_pdf("Tesla annual report"), filename=filename)
    assert stored["metrics"] and stored["metrics"][0]["year"] in expected, stored["metrics"]


def test_pg_two_unlisted_companies_same_year_are_both_kept(pg, fake_llm, monkeypatch):
    from backend.database.metrics import get_metrics
    fake_llm(kpis=dict(GOOD_KPIS, company="Ford Motor Company", revenue=176191000000))
    run_pipeline(monkeypatch, make_pdf("Ford Motor Company Form 10-K 2023"), "annual-report-2023.pdf")
    fake_llm(kpis=dict(GOOD_KPIS, company="General Motors Company", revenue=171842000000))
    run_pipeline(monkeypatch, make_pdf("General Motors Company Form 10-K 2023"), "annual-report-2023.pdf")
    assert sorted(r["company"] for r in get_metrics()) == ["Ford Motor Company", "General Motors Company"]


FILING_HTML = (b'<html><body><div style="display:none"><ix:header>us-gaap:HIDDEN</ix:header></div>'
               b'<p>Apple Inc. Form 10-K fiscal 2024</p><p>Total net sales 391,035</p></body></html>')


def test_html_filing_is_parsed_without_hidden_xbrl():
    text, meta = DocumentParser.parse_document_bytes(FILING_HTML, "AAPL_2024_10k.htm")
    assert "Total net sales" in text and "HIDDEN" not in text
    assert (meta["company"], meta["year"]) == ("Apple", "2024")
