"""Persisted ingestion task state, shared by every worker process, HTTP route and WebSocket."""
import json
from typing import Any, Dict, Literal, Optional, get_args

from sqlalchemy import text

import backend.database.postgres_sql as postgres_sql

TaskStatus = Literal[
    "queued", "parsing", "extracting_kpis", "chunking_embedding", "saving_database", "completed", "failed"
]
STATUSES = get_args(TaskStatus)
TERMINAL_STATUSES = frozenset({"completed", "failed"})
TaskMode = Literal["local", "aws"]


class TaskNotFound(LookupError):
    pass


class TaskAlreadyFinished(Exception):
    """The task reached a terminal status; its state is final."""


def create_task(task_id: str, filename: str, mode: TaskMode = "local") -> None:
    with postgres_sql.get_engine().begin() as conn:
        conn.execute(
            text("INSERT INTO ingestion_tasks (task_id, filename, status, progress, mode) "
                 "VALUES (:task_id, :filename, 'queued', 0, :mode)"),
            {"task_id": task_id, "filename": filename, "mode": mode}
        )


def update_task(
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
    if status not in STATUSES:
        raise ValueError(f"Unknown task status: {status!r}")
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


def set_execution_arn(task_id: str, execution_arn: str) -> None:
    with postgres_sql.get_engine().begin() as conn:
        conn.execute(text("UPDATE ingestion_tasks SET execution_arn = :arn WHERE task_id = :task_id"),
                     {"task_id": task_id, "arn": execution_arn})


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    """The task row as a JSON-safe dict, or None when unknown."""
    with postgres_sql.get_engine().connect() as conn:
        row = conn.execute(
            text("SELECT task_id, filename, status, progress, message, data, mode, execution_arn, updated_at "
                 "FROM ingestion_tasks WHERE task_id = :task_id"),
            {"task_id": task_id}
        ).mappings().first()
    if row is None:
        return None
    return dict(row, updated_at=row["updated_at"].isoformat())
