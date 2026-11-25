from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import botocore.session
import pytest
from botocore.validate import ParamValidator
from fastapi.testclient import TestClient

from backend.agents.research_agent import research_agent
from backend.app import app
from backend.llm.gemini_client import gemini_client
from llm_fakes import ScriptedGemini, function_call, gemini_reply

# One financial_metrics row as psycopg2 returns it: NUMERIC as Decimal, JSONB as list, TIMESTAMP as datetime.
DB_ROW = {
    "id": 1,
    "company": "Apple",
    "year": "2024",
    "revenue": Decimal("391035"),
    "net_income": Decimal("93736"),
    "operating_income": Decimal("123216"),
    "cash_flow": Decimal("118254"),
    "total_assets": Decimal("364980"),
    "total_liabilities": Decimal("308030"),
    "risk_factors": ["Macroeconomic conditions"],
    "growth_drivers": ["Services revenue"],
    "created_at": datetime(2024, 11, 1, 12, 30),
    "rn": 1,
}


class _FakeEngine:
    @contextmanager
    def connect(self):
        yield SimpleNamespace(execute=lambda *args, **kwargs: [SimpleNamespace(_mapping=dict(DB_ROW))])


@pytest.fixture
def db_with_one_row(monkeypatch):
    monkeypatch.setattr("backend.database.metrics.get_engine", lambda: _FakeEngine())


def test_metrics_api_serves_database_rows(db_with_one_row):
    res = TestClient(app).get("/api/metrics")

    assert res.status_code == 200
    row = res.json()[0]
    assert row["company"] == "Apple"
    assert row["created_at"] == "2024-11-01T12:30:00"
    assert (row["risk_factors"], row["growth_drivers"]) == (["Macroeconomic conditions"], ["Services revenue"])


def test_rag_prompt_quotes_stored_risk_factors_whole(db_with_one_row, monkeypatch):
    prompts = []

    def complete(prompt, **kwargs):
        prompts.append(prompt)
        return {"text": "ok", "provider": "gemini:test", "degraded_reason": None}
    monkeypatch.setattr("backend.routes.chat.get_llm_client", lambda: SimpleNamespace(complete=complete))
    monkeypatch.setattr("backend.routes.chat.vector_store.similarity_search", lambda **kwargs: [])

    TestClient(app).post("/api/chat", json={"question": "What are Apple's risks?", "mode": "rag"})

    assert "Risk Factors: Macroeconomic conditions\n" in prompts[0], prompts[0]
    assert "Growth Drivers: Services revenue\n" in prompts[0], prompts[0]


def test_metrics_tool_result_passes_bedrock_converse_validation(db_with_one_row):
    result = research_agent.execute_tool("query_processed_metrics", {"company": "Apple"})
    assert result["success"] and result["metrics"]

    # Validates against the bundled bedrock-runtime model offline, the same check boto3 runs before sending.
    converse = botocore.session.get_session().get_service_model("bedrock-runtime").operation_model("Converse")
    params = {
        "modelId": "test-model",
        "messages": [{
            "role": "user",
            "content": [{"toolResult": {"toolUseId": "t1", "content": [{"json": result}]}}],
        }],
    }
    report = ParamValidator().validate(params, converse.input_shape)
    assert not report.has_errors(), report.generate_report()


def test_metrics_tool_result_reaches_gemini_through_the_sdk(db_with_one_row, monkeypatch):
    # A real google-genai client serializes the tool result; its HTTP transport is faked, so nothing is sent.
    fake = ScriptedGemini(gemini_reply(function_call("query_processed_metrics", {"company": "Apple"})),
                          gemini_reply({"text": "ok"}))
    monkeypatch.setattr(gemini_client, "_client", fake.client)
    out = research_agent.run("Give me a report on Apple")
    assert out["answer"] == "ok", out
    [sent] = fake.function_responses(1)
    row = sent["response"]["result"]["metrics"][0]
    assert (row["company"], row["revenue"], row["created_at"]) == ("Apple", "391035", "2024-11-01T12:30:00"), row
