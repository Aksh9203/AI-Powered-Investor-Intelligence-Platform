"""The AWS mode state machine (infra/statemachine.asl.json).

The sfn_local tests run it in Step Functions Local with every Lambda and DynamoDB task mocked:
    python -m pytest -m sfn_local tests/test_statemachine.py
They start and remove an amazon/aws-stepfunctions-local container, and skip when Docker is unavailable.
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import boto3
import pytest

ASL = (Path(__file__).resolve().parent.parent / "infra" / "statemachine.asl.json").read_text()
PLACEHOLDERS = {"TasksTable", "ParseFunctionArn", "ExtractFunctionArn", "EmbedFunctionArn", "SaveFunctionArn"}
LAMBDA_STEPS = ["Parse", "Extract", "Embed", "Save"]
LAMBDA_RETRIES = [
    {"ErrorEquals": ["GeminiRateLimited"], "IntervalSeconds": 20, "BackoffRate": 2.0, "MaxAttempts": 5},
    {"ErrorEquals": ["Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException",
                     "Lambda.TooManyRequestsException"], "IntervalSeconds": 2, "BackoffRate": 2.0, "MaxAttempts": 3},
]


def test_definition_uses_only_contract_placeholders_and_guards_every_lambda_step():
    assert set(re.findall(r"\$\{(\w+)\}", ASL)) == PLACEHOLDERS
    states = json.loads(ASL)["States"]
    lambdas = {name: s for name, s in states.items() if s.get("Resource") == "arn:aws:states:::lambda:invoke"}
    assert sorted(lambdas) == sorted(LAMBDA_STEPS)
    for name, state in lambdas.items():
        assert state["Parameters"]["FunctionName"] == f"${{{name}FunctionArn}}"
        assert state["Retry"] == LAMBDA_RETRIES, name
    for name, state in states.items():
        if state["Type"] == "Task" and name != "MarkFailed":
            assert [c["ErrorEquals"] for c in state["Catch"]] == [["States.ALL"]], name


# --- Step Functions Local ---------------------------------------------------------------------

FAKE_SUBSTITUTIONS = {"TasksTable": "tasks-table",
                      **{f"{s}FunctionArn": f"arn:aws:lambda:us-east-1:123456789012:function:{s.lower()}"
                         for s in LAMBDA_STEPS}}
MACHINE = "ingestion"
INPUT = {"task_id": "task-1", "bucket": "reports", "key": "uploads/task-1/10k.pdf", "filename": "10k.pdf"}
PARSED = {"task_id": "task-1", "bucket": "reports", "filename": "10k.pdf", "parsed_key": "work/task-1/parsed.json"}
EXTRACTED = {**PARSED, "kpis_key": "work/task-1/kpis.json", "company": "Apple", "year": 2024}
EMBEDDED = {**EXTRACTED, "chunks_key": "work/task-1/chunks.json"}
SAVED = {**EMBEDDED, "data_json": json.dumps({"company": "Apple", "revenue": 391.0})}
UPDATE_STATES = ["MarkParsing", "MarkExtracting", "MarkEmbedding", "MarkSaving", "MarkCompleted", "MarkFailed"]
HAPPY = {**{s: "UpdateOk" for s in UPDATE_STATES},
         "Parse": "ParseOk", "Extract": "ExtractOk", "Embed": "EmbedOk", "Save": "SaveOk"}


def returns(payload):
    return {"Return": {"StatusCode": 200, "Payload": payload}}


def lambda_error(error, message):
    """What lambda:invoke reports when a Python handler raises."""
    return {"Throw": {"Error": error, "Cause": json.dumps({"errorMessage": message, "errorType": error})}}


MOCK_CONFIG = {
    "StateMachines": {MACHINE: {"TestCases": {
        "HappyPath": HAPPY,
        "ExtractRateLimited": {**HAPPY, "Extract": "ExtractRateLimitedOnce"},
        "EmbedFails": {**HAPPY, "Embed": "EmbedFails"},
        "SaveTimesOut": {**HAPPY, "Save": "SaveTimesOut"},
    }}},
    "MockedResponses": {
        "UpdateOk": {"0": {"Return": {}}},
        "ParseOk": {"0": returns(PARSED)},
        "ExtractOk": {"0": returns(EXTRACTED)},
        "EmbedOk": {"0": returns(EMBEDDED)},
        "SaveOk": {"0": returns(SAVED)},
        "ExtractRateLimitedOnce": {"0": lambda_error("GeminiRateLimited", "429 RESOURCE_EXHAUSTED"),
                                   "1": returns(EXTRACTED)},
        "EmbedFails": {"0": lambda_error("ValueError", "no text chunks to embed")},
        # Not a handler error: the Cause is plain text, so the message falls back to the error name.
        "SaveTimesOut": {"0": {"Throw": {"Error": "States.Timeout", "Cause": "Task timed out"}}},
    },
}


@pytest.fixture(scope="module")
def sfn(tmp_path_factory):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not available")
    mock_file = tmp_path_factory.mktemp("sfn") / "mock-config.json"
    mock_file.write_text(json.dumps(MOCK_CONFIG))
    container = os.environ.get("SFN_LOCAL_CONTAINER", "sfn-local-tests")
    subprocess.run(["docker", "run", "-d", "--rm", "--name", container, "-p", "127.0.0.1::8083",
                    "-v", f"{mock_file}:/mock-config.json:ro", "-e", "SFN_MOCK_CONFIG=/mock-config.json",
                    "-e", "AWS_DEFAULT_REGION=us-east-1", "-e", "AWS_ACCESS_KEY_ID=test",
                    "-e", "AWS_SECRET_ACCESS_KEY=test", "amazon/aws-stepfunctions-local"],
                   check=True, capture_output=True)
    try:
        port = subprocess.run(["docker", "port", container, "8083"], check=True, capture_output=True,
                              text=True).stdout.splitlines()[0].rsplit(":", 1)[1]
        client = boto3.client("stepfunctions", endpoint_url=f"http://127.0.0.1:{port}", region_name="us-east-1",
                              aws_access_key_id="test", aws_secret_access_key="test")
        deadline = time.monotonic() + 60
        while True:
            try:
                client.list_state_machines()
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        definition = ASL
        for name, value in FAKE_SUBSTITUTIONS.items():
            definition = definition.replace(f"${{{name}}}", value)
        arn = client.create_state_machine(name=MACHINE, definition=definition,
                                          roleArn="arn:aws:iam::123456789012:role/sfn")["stateMachineArn"]
        yield client, arn
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)


def run(sfn, test_case):
    """Run one mock test case; return its final status, the states it entered, and its task calls."""
    client, arn = sfn
    execution = client.start_execution(stateMachineArn=f"{arn}#{test_case}", input=json.dumps(INPUT))["executionArn"]
    deadline = time.monotonic() + 120
    while (status := client.describe_execution(executionArn=execution)["status"]) == "RUNNING":
        assert time.monotonic() < deadline, f"{test_case} still running"
        time.sleep(0.5)
    entered, calls, state = [], [], None
    for event in client.get_execution_history(executionArn=execution, maxResults=1000)["events"]:
        if event["type"].endswith("StateEntered"):
            state = event["stateEnteredEventDetails"]["name"]
            entered.append(state)
        elif event["type"] == "TaskScheduled":
            calls.append((state, json.loads(event["taskScheduledEventDetails"]["parameters"])))
    return status, entered, calls


def task_writes(calls):
    """Each DynamoDB updateItem as (state, attributes it sets), checking it targets this task's row."""
    writes = []
    for state, params in calls:
        if "UpdateExpression" not in params:
            continue
        assert params["TableName"] == "tasks-table"
        assert params["Key"] == {"task_id": {"S": "task-1"}}
        names, values = params["ExpressionAttributeNames"], params["ExpressionAttributeValues"]
        attrs = {}
        for assignment in params["UpdateExpression"].removeprefix("SET ").split(", "):
            name, value = assignment.split(" = ")
            attrs[names[name]] = next(iter(values[value].values()))
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+Z", attrs.pop("updated_at")), state
        writes.append((state, attrs))
    return writes


def lambda_payloads(calls, step):
    return [params["Payload"] for state, params in calls if state == step]


PROGRESS_WRITES = [
    ("MarkParsing", {"status": "parsing", "progress": "10", "message": "Parsing financial document..."}),
    ("MarkExtracting", {"status": "extracting_kpis", "progress": "30", "message": "Extracting structured KPIs..."}),
    ("MarkEmbedding", {"status": "chunking_embedding", "progress": "55",
                       "message": "Generating embeddings & indexing in pgvector for Apple (2024)..."}),
    ("MarkSaving", {"status": "saving_database", "progress": "90", "message": "Persisting metrics to PostgreSQL..."}),
]
COMPLETED_WRITE = ("MarkCompleted", {
    "status": "completed", "progress": "100",
    "message": "Document ingestion and KPI extraction completed successfully!", "data": SAVED["data_json"]})


@pytest.mark.sfn_local
def test_happy_path_reports_each_step_and_completes_with_the_kpis(sfn):
    status, entered, calls = run(sfn, "HappyPath")

    assert status == "SUCCEEDED"
    assert entered == ["MarkParsing", "Parse", "MarkExtracting", "Extract", "MarkEmbedding", "Embed",
                       "MarkSaving", "Save", "MarkCompleted"]
    assert task_writes(calls) == PROGRESS_WRITES + [COMPLETED_WRITE]
    # Each handler gets exactly what the previous one returned.
    assert lambda_payloads(calls, "Parse") == [INPUT]
    assert lambda_payloads(calls, "Extract") == [PARSED]
    assert lambda_payloads(calls, "Embed") == [EXTRACTED]
    assert lambda_payloads(calls, "Save") == [EMBEDDED]


@pytest.mark.sfn_local
def test_gemini_rate_limit_on_extract_is_retried_then_passes(sfn):
    status, entered, calls = run(sfn, "ExtractRateLimited")

    assert status == "SUCCEEDED"
    assert lambda_payloads(calls, "Extract") == [PARSED, PARSED]
    assert task_writes(calls) == PROGRESS_WRITES + [COMPLETED_WRITE]


@pytest.mark.sfn_local
@pytest.mark.parametrize("test_case, failed_step, message", [
    ("EmbedFails", "Embed", "Ingestion failed: no text chunks to embed"),
    ("SaveTimesOut", "Save", "Ingestion failed: States.Timeout"),
])
def test_step_failure_marks_the_task_failed_and_fails_the_execution(sfn, test_case, failed_step, message):
    status, entered, calls = run(sfn, test_case)

    assert status == "FAILED"
    assert len(lambda_payloads(calls, failed_step)) == 1  # not a retried error
    assert entered[-2:] == ["MarkFailed", "IngestionFailed"]
    writes = task_writes(calls)
    assert writes[-1] == ("MarkFailed", {"status": "failed", "message": message})
    assert "MarkCompleted" not in entered
