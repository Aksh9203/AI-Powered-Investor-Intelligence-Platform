"""Missing metrics are stored as NULL, never as 0; display strings parse to their full value."""
import pytest

from backend.database.save_metrics import parse_currency
from ingestion_support import GOOD_KPIS, SM, FakeEngine, fake_llm, pg, run_pipeline  # noqa: F401


@pytest.mark.parametrize("raw", [None, "", "N/A", "null", "nan"])
def test_missing_or_unparseable_is_none(raw):
    assert parse_currency(raw) is None


@pytest.mark.parametrize("raw, expected", [
    ("$96.77B", 96_770_000_000.0),
    ("$383.29B", 383_290_000_000.0),
    ("$1.5M", 1_500_000.0),
    ("(1,234)", -1234.0),
    ("$0", 0.0),
    (0, 0.0),
    (96773000000, 96773000000.0),
])
def test_numbers_and_display_strings_parse(raw, expected):
    assert parse_currency(raw) == expected


def test_null_metrics_are_saved_as_null(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(SM, "get_engine", lambda: engine)
    SM.save_metrics("Tesla", 2023, dict(GOOD_KPIS, net_income=None, cash_flow=None, total_assets=0))
    row = engine.committed[-1]  # the INSERT, after the DELETE of any earlier row
    assert (row["net_income"], row["cash_flow"], row["total_assets"]) == (None, None, 0.0)


def test_pg_missing_metrics_saved_as_null_not_zero(pg, fake_llm, monkeypatch):
    fake_llm(kpis=dict(GOOD_KPIS, net_income=None, cash_flow=None))
    assert run_pipeline(monkeypatch)[-1][0] == "completed"
    from backend.database.metrics import get_metrics
    row = get_metrics()[0]
    assert (row["net_income"], row["cash_flow"]) == (None, None)
