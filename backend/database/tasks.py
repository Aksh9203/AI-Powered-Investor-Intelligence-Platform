"""
Persisted ingestion task state, shared by every worker process, HTTP route and WebSocket.
Local mode keeps it in Postgres. AWS mode keeps it in DynamoDB, where the state machine
records each step, so the app reads progress without receiving any callback.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Literal, Optional, get_args

import boto3
from botocore.exceptions import ClientError
from sqlalchemy import text

import backend.database.postgres_sql as postgres_sql
from backend.config.settings import get_settings

TaskStatus = Literal[
    "queued", "parsing", "extracting_kpis", "chunking_embedding", "saving_database", "completed", "failed"
]
STATUSES = get_args(TaskStatus)
TERMINAL_STATUSES = frozenset({"completed", "failed"})
TaskMode = Literal["local", "aws"]
TASK_TTL = timedelta(days=30)
# Longer than the slowest healthy gap between two updates: AWS mode's Embed step can run six attempts
# (five GeminiRateLimited retries) at its 900 s Lambda timeout plus 620 s of backoff, about 100 minutes.
STALE_AFTER = timedelta(hours=2)
# A local run touches its task every minute (routes/ingestion.py HEARTBEAT_SECONDS) until it ends, so
# five quiet minutes mean the process running it is gone.
LOCAL_STALE_AFTER = timedelta(minutes=5)
ABANDONED = "The task stopped reporting progress, so whatever was running it has stopped. Try again."


class TaskNotFound(LookupError):
    pass


class TaskAlreadyFinished(Exception):
    """The task reached a terminal status; its state is final."""


def _check_status(status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"Unknown task status: {status!r}")


def _unless_abandoned(task: Dict[str, Any]) -> Dict[str, Any]:
    """
    Reports an unfinished task with no update for STALE_AFTER as failed, or for LOCAL_STALE_AFTER once a
    local run has started (a queued one may still be waiting for a free thread): its worker died (a restart, or an error while recording the failure), so nothing will finish it. Only
    the read changes, so a late update from a worker that was merely slow still lands.
    """
    if task["status"] in TERMINAL_STATUSES or not task["updated_at"]:
        return task
    limit = LOCAL_STALE_AFTER if task.get("mode") == "local" and task["status"] != "queued" else STALE_AFTER
    if datetime.now(timezone.utc) - datetime.fromisoformat(task["updated_at"]) <= limit:
        return task
    return dict(task, status="failed", message=ABANDONED)


class PostgresTaskStore:
    """Local mode: one row per task in ingestion_tasks."""

    def create_task(self, task_id: str, filename: str, mode: TaskMode = "local") -> None:
        with postgres_sql.get_engine().begin() as conn:
            conn.execute(
                text("INSERT INTO ingestion_tasks (task_id, filename, status, progress, mode) "
                     "VALUES (:task_id, :filename, 'queued', 0, :mode)"),
                {"task_id": task_id, "filename": filename, "mode": mode}
            )

    def update_task(
        self,
        task_id: str,
        status: TaskStatus,
        progress: int,
        message: Optional[str],
        data: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Replaces the task's status snapshot. Raises TaskNotFound for an unknown task and
        TaskAlreadyFinished once the task is terminal, so a finished task never changes.
        """
        _check_status(status)
        with postgres_sql.get_engine().begin() as conn:
            updated = conn.execute(
                text("UPDATE ingestion_tasks SET status = :status, progress = :progress, message = :message, "
                     "data = CAST(:data AS JSONB), updated_at = now() "
                     "WHERE task_id = :task_id AND status <> ALL(:terminal)"),
                {"task_id": task_id, "status": status, "progress": progress, "message": message,
                 "data": None if data is None else json.dumps(data), "terminal": list(TERMINAL_STATUSES)}
            ).rowcount
            if not updated:
                exists = conn.execute(text("SELECT 1 FROM ingestion_tasks WHERE task_id = :task_id"),
                                      {"task_id": task_id}).first()
                raise TaskAlreadyFinished(task_id) if exists else TaskNotFound(task_id)

    def touch(self, task_id: str) -> None:
        """Records that a local run is still working on an unfinished task; a finished task never changes."""
        with postgres_sql.get_engine().begin() as conn:
            conn.execute(text("UPDATE ingestion_tasks SET updated_at = now() "
                              "WHERE task_id = :task_id AND status <> ALL(:terminal)"),
                         {"task_id": task_id, "terminal": list(TERMINAL_STATUSES)})

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """The task row as a JSON-safe dict, or None when unknown."""
        with postgres_sql.get_engine().connect() as conn:
            row = conn.execute(
                text("SELECT task_id, filename, status, progress, message, data, mode, execution_arn, updated_at "
                     "FROM ingestion_tasks WHERE task_id = :task_id"),
                {"task_id": task_id}
            ).mappings().first()
        if row is None:
            return None
        return _unless_abandoned(dict(row, updated_at=row["updated_at"].isoformat()))


class DynamoDBTaskStore:
    """
    AWS mode: one item per task in the DYNAMODB_TASKS_TABLE table. The state machine updates the
    same item after each step, so get_task returns its progress in the same shape as Postgres.
    """

    def __init__(self, table: str):
        self.table = table
        self._client = None

    @property
    def client(self):
        if self._client is None:
            settings = get_settings()
            kwargs = {"region_name": settings.AWS_REGION}
            if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
                kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
                kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
                if settings.AWS_SESSION_TOKEN:
                    kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN
            self._client = boto3.client("dynamodb", **kwargs)
        return self._client

    def create_task(self, task_id: str, filename: str, mode: TaskMode = "aws") -> None:
        now = datetime.now(timezone.utc)
        self.client.put_item(
            TableName=self.table,
            Item={
                "task_id": {"S": task_id}, "filename": {"S": filename}, "mode": {"S": mode},
                "status": {"S": "queued"}, "progress": {"N": "0"},
                "created_at": {"S": now.isoformat()}, "updated_at": {"S": now.isoformat()},
                "expires_at": {"N": str(int((now + TASK_TTL).timestamp()))},
            },
            ConditionExpression="attribute_not_exists(task_id)",
        )

    def update_task(
        self,
        task_id: str,
        status: TaskStatus,
        progress: int,
        message: Optional[str],
        data: Optional[Dict[str, Any]] = None
    ) -> None:
        """Same contract as PostgresTaskStore.update_task; DynamoDB enforces the terminal guard."""
        _check_status(status)
        values = {":status": {"S": status}, ":progress": {"N": str(progress)},
                  ":now": {"S": datetime.now(timezone.utc).isoformat()},
                  ":completed": {"S": "completed"}, ":failed": {"S": "failed"}}
        sets, removes = ["#status = :status", "#progress = :progress", "updated_at = :now"], []
        for name, value in (("message", message), ("data", None if data is None else json.dumps(data))):
            if value is None:
                removes.append(f"#{name}")
            else:
                sets.append(f"#{name} = :{name}")
                values[f":{name}"] = {"S": value}
        try:
            self.client.update_item(
                TableName=self.table,
                Key={"task_id": {"S": task_id}},
                UpdateExpression="SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else ""),
                ConditionExpression="attribute_exists(task_id) AND NOT (#status IN (:completed, :failed))",
                ExpressionAttributeNames={"#status": "status", "#progress": "progress", "#message": "message",
                                          "#data": "data"},
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise TaskAlreadyFinished(task_id) if self.get_task(task_id) else TaskNotFound(task_id)

    def set_execution(self, task_id: str, execution_arn: str, s3_key: str) -> None:
        """Records the Step Functions run processing the task and the S3 key of its PDF."""
        self.client.update_item(
            TableName=self.table,
            Key={"task_id": {"S": task_id}},
            UpdateExpression="SET execution_arn = :arn, s3_key = :key",
            ConditionExpression="attribute_exists(task_id)",
            ExpressionAttributeValues={":arn": {"S": execution_arn}, ":key": {"S": s3_key}},
        )

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """The item as the same JSON-safe dict PostgresTaskStore.get_task returns, or None when unknown."""
        item = self.client.get_item(TableName=self.table, Key={"task_id": {"S": task_id}},
                                    ConsistentRead=True).get("Item")
        if item is None:
            return None

        def string(name):
            return item[name]["S"] if name in item else None
        return _unless_abandoned({
            "task_id": string("task_id"), "filename": string("filename"), "status": string("status"),
            "progress": int(item["progress"]["N"]), "message": string("message"),
            "data": json.loads(item["data"]["S"]) if "data" in item else None,
            "mode": string("mode"), "execution_arn": string("execution_arn"), "updated_at": string("updated_at"),
        })


def _pick_store():
    settings = get_settings()
    if settings.STEP_FUNCTIONS_STATE_MACHINE_ARN:
        return DynamoDBTaskStore(settings.DYNAMODB_TASKS_TABLE)
    return PostgresTaskStore()


_store = _pick_store()
create_task = _store.create_task
update_task = _store.update_task
get_task = _store.get_task
set_execution = getattr(_store, "set_execution", None)  # AWS mode only: local mode never starts a run
touch = getattr(_store, "touch", None)  # local mode only: the state machine reports AWS runs
