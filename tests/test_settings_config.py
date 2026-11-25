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


@pytest.mark.parametrize("value", ['"gemini"', "foo", ""])
def test_unknown_llm_provider_fails_at_startup(monkeypatch, value):
    monkeypatch.setenv("LLM_PROVIDER", value)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    assert "gemini" in str(exc.value) and "bedrock" in str(exc.value)


@pytest.mark.parametrize("value, expected", [("gemini", "gemini"), ("bedrock", "bedrock"), ("Gemini", "gemini")])
def test_known_llm_provider_loads(monkeypatch, value, expected):
    monkeypatch.setenv("LLM_PROVIDER", value)
    assert Settings(_env_file=None).LLM_PROVIDER == expected


def test_aws_mode_without_a_dynamodb_table_fails_at_startup(monkeypatch):
    monkeypatch.setenv("STEP_FUNCTIONS_STATE_MACHINE_ARN", "arn:aws:states:us-east-1:000000000000:stateMachine:x")
    monkeypatch.delenv("DYNAMODB_TASKS_TABLE", raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    assert "DYNAMODB_TASKS_TABLE" in str(exc.value)
    monkeypatch.setenv("DYNAMODB_TASKS_TABLE", "ingestion-tasks")
    assert Settings(_env_file=None).DYNAMODB_TASKS_TABLE == "ingestion-tasks"


def test_env_example_has_no_quotes_docker_would_keep():
    values = docker_env_file(ENV_EXAMPLE)
    quoted = {k: v for k, v in values.items() if v[:1] in ('"', "'")}
    assert quoted == {}
    assert values["API_KEY"] == ""
    assert values["LLM_PROVIDER"] == "gemini"
    assert values["DYNAMODB_TASKS_TABLE"] == ""


def test_env_example_parses_the_same_in_dotenv_and_docker():
    assert dotenv_values(ENV_EXAMPLE) == docker_env_file(ENV_EXAMPLE)
