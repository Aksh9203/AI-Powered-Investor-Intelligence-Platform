import os

import pytest
from dotenv import dotenv_values
from pydantic import ValidationError

from backend.config.settings import Settings

ENV_EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env.example")


def docker_env_file(path):
    """Parse like `docker run --env-file`: KEY=VALUE per line, `#` lines and blanks skipped, quotes kept literally."""
    with open(path, encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def test_aws_mode_without_dynamodb_tables_fails_at_startup(monkeypatch):
    monkeypatch.setenv("STEP_FUNCTIONS_STATE_MACHINE_ARN", "arn:aws:states:us-east-1:000000000000:stateMachine:x")
    for var in ("DYNAMODB_TASKS_TABLE", "DYNAMODB_METRICS_TABLE", "DYNAMODB_CHUNKS_TABLE"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    for var in ("DYNAMODB_TASKS_TABLE", "DYNAMODB_METRICS_TABLE", "DYNAMODB_CHUNKS_TABLE"):
        assert var in str(exc.value)

    monkeypatch.setenv("DYNAMODB_TASKS_TABLE", "ingestion-tasks")
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    assert "DYNAMODB_METRICS_TABLE" in str(exc.value)
    assert "DYNAMODB_CHUNKS_TABLE" in str(exc.value)

    monkeypatch.setenv("DYNAMODB_METRICS_TABLE", "financial-metrics")
    monkeypatch.setenv("DYNAMODB_CHUNKS_TABLE", "document-chunks")
    loaded = Settings(_env_file=None)
    assert loaded.DYNAMODB_TASKS_TABLE == "ingestion-tasks"
    assert loaded.DYNAMODB_METRICS_TABLE == "financial-metrics"
    assert loaded.DYNAMODB_CHUNKS_TABLE == "document-chunks"


def test_env_example_has_no_quotes_docker_would_keep():
    values = docker_env_file(ENV_EXAMPLE)
    quoted = {k: v for k, v in values.items() if v[:1] in ('"', "'")}
    assert quoted == {}
    assert values["API_KEY"] == ""
    assert values["DYNAMODB_TASKS_TABLE"] == ""
    assert values["DYNAMODB_METRICS_TABLE"] == ""
    assert values["DYNAMODB_CHUNKS_TABLE"] == ""


def test_env_example_parses_the_same_in_dotenv_and_docker():
    assert dotenv_values(ENV_EXAMPLE) == docker_env_file(ENV_EXAMPLE)
