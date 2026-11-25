import os

from dotenv import dotenv_values

ENV_EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env.example")


def docker_env_file(path):
    """Parse like `docker run --env-file`: KEY=VALUE per line, `#` lines and blanks skipped, quotes kept literally."""
    with open(path, encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def test_env_example_has_no_quotes_docker_would_keep():
    values = docker_env_file(ENV_EXAMPLE)
    quoted = {k: v for k, v in values.items() if v[:1] in ('"', "'")}
    assert quoted == {}
    assert values["API_KEY"] == ""


def test_env_example_parses_the_same_in_dotenv_and_docker():
    assert dotenv_values(ENV_EXAMPLE) == docker_env_file(ENV_EXAMPLE)
