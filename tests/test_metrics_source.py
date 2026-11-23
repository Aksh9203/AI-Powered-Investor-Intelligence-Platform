import pytest
from fastapi.testclient import TestClient

from backend.app import app

DB_ROW = {"id": 7, "company": "Apple", "year": "2024", "revenue": "391035"}


def _offline():
    raise ConnectionError("database down")


@pytest.mark.parametrize("get_metrics, expected_source", [
    (_offline, "sample"),
    (lambda: [], "sample"),
    (lambda: [dict(DB_ROW)], "database"),
], ids=["db-down", "db-empty", "db-rows"])
def test_metrics_say_whether_they_are_sample_or_database_data(monkeypatch, get_metrics, expected_source):
    monkeypatch.setattr("backend.database.metrics.get_metrics", get_metrics)
    client = TestClient(app)

    metrics = client.get("/api/metrics").json()
    assert isinstance(metrics, list) and metrics
    assert {row["source"] for row in metrics} == {expected_source}

    assert client.get("/").context["metrics_source"] == expected_source
