"""The AWS-mode task store writes and reads the DynamoDB item the state machine also updates.
Every call runs on a botocore Stubber with dummy credentials; nothing reaches AWS."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import backend.database.tasks as tasks
from ingestion_support import dynamo, dynamo_item  # noqa: F401

KEY = {"task_id": {"S": "t1"}}


def condition_failed(dynamo):
    dynamo.stub.add_client_error("update_item", service_error_code="ConditionalCheckFailedException",
                                 http_status_code=400)


def test_create_writes_a_queued_item_that_expires_in_30_days(dynamo):
    dynamo.stub.add_response("put_item", {})
    dynamo.store.create_task("t1", "tesla-2023.pdf")
    ((op, params),) = dynamo.sent
    item = params["Item"]
    assert (op, params["TableName"]) == ("PutItem", "tasks-test")
    assert {k: item[k] for k in ("task_id", "filename", "mode", "status", "progress")} == {
        "task_id": {"S": "t1"}, "filename": {"S": "tesla-2023.pdf"}, "mode": {"S": "aws"},
        "status": {"S": "queued"}, "progress": {"N": "0"}}
    created = datetime.fromisoformat(item["created_at"]["S"])
    assert item["updated_at"] == item["created_at"]
    assert int(item["expires_at"]["N"]) == int((created + timedelta(days=30)).timestamp())


def test_get_reads_consistently_and_returns_the_api_shape(dynamo):
    arn = "arn:aws:states:us-east-1:000000000000:execution:fake:x"
    dynamo.stub.add_response("get_item", {"Item": dynamo_item(
        status="completed", progress=100, message="Done", data={"company": "Tesla", "revenue": 1.5},
        execution_arn=arn, updated_at="2026-11-25T10:00:05+00:00")})
    task = dynamo.store.get_task("t1")
    assert dynamo.sent == [("GetItem", {"TableName": "tasks-test", "Key": KEY, "ConsistentRead": True})]
    assert task == {"task_id": "t1", "filename": "a.pdf", "status": "completed", "progress": 100,
                    "message": "Done", "data": {"company": "Tesla", "revenue": 1.5}, "mode": "aws",
                    "execution_arn": arn, "updated_at": "2026-11-25T10:00:05+00:00"}
    assert json.loads(json.dumps(task)) == task


@pytest.mark.parametrize("status, age, shown", [
    ("parsing", timedelta(hours=3), "failed"),
    ("parsing", timedelta(minutes=5), "parsing"),
    ("completed", timedelta(hours=3), "completed"),
], ids=["stale", "fresh", "terminal"])
def test_get_reports_an_unfinished_item_with_no_recent_update_as_failed(dynamo, status, age, shown):
    # The state machine writes $$.State.EnteredTime: UTC with milliseconds and a Z suffix.
    at = (datetime.now(timezone.utc) - age).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    dynamo.stub.add_response("get_item", {"Item": dynamo_item(status=status, progress=10, message="Working",
                                                              updated_at=at)})
    task = dynamo.store.get_task("t1")
    assert (task["status"], task["progress"], task["updated_at"]) == (shown, 10, at)
    assert task["message"] == (tasks.ABANDONED if shown != status else "Working")
    assert [op for op, _ in dynamo.sent] == ["GetItem"]  # reported, not written back


def test_get_of_a_queued_item_has_null_fields(dynamo):
    dynamo.stub.add_response("get_item", {"Item": dynamo_item()})
    task = dynamo.store.get_task("t1")
    assert (task["status"], task["progress"], task["message"], task["data"], task["execution_arn"]) == (
        "queued", 0, None, None, None)


def test_get_of_an_unknown_task_is_none(dynamo):
    dynamo.stub.add_response("get_item", {})
    assert dynamo.store.get_task("nope") is None


def test_update_writes_status_progress_message_and_data_as_json(dynamo):
    dynamo.stub.add_response("update_item", {})
    dynamo.store.update_task("t1", "completed", 100, "Done", {"company": "Tesla"})
    ((op, params),) = dynamo.sent
    assert (op, params["TableName"], params["Key"]) == ("UpdateItem", "tasks-test", KEY)
    assert {":status": {"S": "completed"}, ":progress": {"N": "100"}, ":message": {"S": "Done"},
            ":data": {"S": json.dumps({"company": "Tesla"})}}.items() <= params["ExpressionAttributeValues"].items()


def test_update_is_conditional_on_an_existing_unfinished_task(dynamo):
    dynamo.stub.add_response("update_item", {})
    dynamo.store.update_task("t1", "parsing", 10, "Parsing")
    ((_, params),) = dynamo.sent
    # DynamoDB evaluates the guard, so all a stub can check is that it is sent with both terminal statuses.
    assert "attribute_exists" in params["ConditionExpression"]
    sent_strings = {v["S"] for v in params["ExpressionAttributeValues"].values() if "S" in v}
    assert {"completed", "failed"} <= sent_strings


def test_update_on_a_finished_task_raises_task_already_finished(dynamo):
    condition_failed(dynamo)
    dynamo.stub.add_response("get_item", {"Item": dynamo_item(status="failed", progress=30)})
    with pytest.raises(tasks.TaskAlreadyFinished):
        dynamo.store.update_task("t1", "completed", 100, "Done")


def test_update_on_an_unknown_task_raises_task_not_found(dynamo):
    condition_failed(dynamo)
    dynamo.stub.add_response("get_item", {})
    with pytest.raises(tasks.TaskNotFound):
        dynamo.store.update_task("t1", "parsing", 10, "Parsing")


def test_update_rejects_unknown_status_without_calling_dynamodb(dynamo):
    with pytest.raises(ValueError):
        dynamo.store.update_task("t1", "done", 100, "ok")
    assert dynamo.sent == []


def test_set_execution_stores_the_run_and_the_s3_key_on_an_existing_task(dynamo):
    arn = "arn:aws:states:us-east-1:000000000000:execution:fake:x"
    dynamo.stub.add_response("update_item", {})
    dynamo.store.set_execution("t1", arn, "raw_reports/d1/a.pdf")
    ((op, params),) = dynamo.sent
    assert (op, params["Key"]) == ("UpdateItem", KEY)
    assert {":arn": {"S": arn}, ":key": {"S": "raw_reports/d1/a.pdf"}}.items() <= params["ExpressionAttributeValues"].items()
    assert "attribute_exists" in params["ConditionExpression"]  # never creates a stray item without a TTL
