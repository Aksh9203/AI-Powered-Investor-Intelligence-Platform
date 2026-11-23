import logging
import uuid
from typing import Any, Dict, Optional
from anyio import from_thread
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, BackgroundTasks, File, UploadFile, HTTPException, Request, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.ingestion.s3_upload import s3_uploader
from backend.ingestion.step_functions_trigger import step_functions_trigger
from backend.ingestion.document_parser import document_parser, resolve_company_and_year
from backend.rag.chunker import chunker
from backend.rag.kpi_extractor import kpi_extractor
from backend.vectorstore.pgvector_store import vector_store
from backend.config.security import limiter, verify_api_key
from backend.database import tasks
from backend.routes.websocket import ws_manager

logger = logging.getLogger("backend.routes.ingestion")
router = APIRouter()

TASK_STORE_UNAVAILABLE = "Task store unavailable: the database is unreachable, so documents cannot be ingested right now."


def publish_status(task_id: str, status: str, progress: int, message: str, data: dict = None) -> None:
    """
    Records a status update on the task row, which GET /api/tasks and /ws/ingestion read,
    and echoes it to this worker's /ws/status subscribers. Call from a worker thread.
    """
    tasks.update_task(task_id, status, progress, message, data)
    try:
        from_thread.run(ws_manager.broadcast_status, task_id, status, progress, message, data)
    except RuntimeError:
        pass  # not on an AnyIO worker thread (a direct call), so there is no event loop to broadcast on


def process_document_pipeline(
    task_id: str,
    file_bytes: bytes,
    filename: str,
    s3_info: dict
):
    """
    Local worker for one upload. A plain def, so FastAPI runs it in its threadpool and the
    blocking parser, LLM and database calls never stall the event loop.
    """
    progress = 0

    def report(status, new_progress, message, data=None):
        nonlocal progress
        progress = new_progress
        publish_status(task_id, status, progress, message, data)

    try:
        report("parsing", 10, "Parsing financial document...")

        # 1. Parse PDF
        full_text, meta = document_parser.parse_pdf_bytes(file_bytes, filename)

        report("extracting_kpis", 30, "Extracting structured KPIs...")

        # 2. Extract KPIs first: the LLM's company and year label the chunks and the metrics row
        kpis = kpi_extractor.extract_kpis(
            document_text=full_text,
            company_hint=meta["company"],
            year_hint=meta["year"]
        )
        company, year = resolve_company_and_year(kpis.get("company"), kpis.get("year"), meta)
        kpis = dict(kpis, company=company, year=str(year))

        report("chunking_embedding", 55, f"Generating embeddings & indexing in pgvector for {company} ({year})...")

        # 3. Chunk text and save to pgvector
        chunks = chunker.chunk_text(
            text=full_text,
            company=company,
            year=str(year),
            document_id=s3_info.get("document_id", task_id)
        )
        vector_store.add_chunks(chunks, document_name=filename)

        report("saving_database", 90, "Persisting metrics to PostgreSQL...")

        # 4. Save structured metrics using user's database module
        from backend.database.save_metrics import save_metrics
        save_metrics(company=company, year=year, metrics=kpis)
        logger.info(f"Successfully saved metrics for {company} ({year})")

        report("completed", 100, "Document ingestion and KPI extraction completed successfully!", kpis)

    except Exception as exc:
        logger.exception(f"Ingestion task {task_id} failed")
        # Driver errors can span many lines (SQL, parameters); clients get the first one.
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200]
        publish_status(task_id, "failed", progress, f"Ingestion failed: {reason}")


@router.post("/upload", dependencies=[Depends(verify_api_key)])
@limiter.limit("10/minute")
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...)
):
    """
    Intake endpoint for raw 10-K/10-Q PDFs.
    Records a queued task, stores the file and initiates the asynchronous processing pipeline.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF documents are supported.")

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    task_id = str(uuid.uuid4())
    mode = "aws" if step_functions_trigger.state_machine_arn else "local"

    # 1. Record the task first: progress lives in the database, so without it the upload can't be tracked
    try:
        await run_in_threadpool(tasks.create_task, task_id, file.filename, mode)
    except Exception:
        logger.exception("Could not create ingestion task")
        raise HTTPException(status_code=503, detail=TASK_STORE_UNAVAILABLE)

    if mode == "local":
        # 2. Keep the file on local disk and process it in this app
        s3_info = s3_uploader.save_local(file_bytes, file.filename)
        background_tasks.add_task(
            process_document_pipeline,
            task_id=task_id,
            file_bytes=file_bytes,
            filename=file.filename,
            s3_info=s3_info
        )
    else:
        # 2. AWS mode: the state machine does the work and reports progress to POST /api/tasks/{id}/events
        s3_info = await run_aws_step(task_id, "S3 upload", s3_uploader.upload_file_bytes, file_bytes, file.filename)
        execution = await run_aws_step(
            task_id, "Step Functions start_execution", step_functions_trigger.trigger_pipeline,
            task_id, s3_info["s3_bucket"], s3_info["s3_key"], file.filename
        )
        await run_in_threadpool(tasks.set_execution_arn, task_id, execution["execution_arn"])

    return JSONResponse(
        status_code=200,
        content={
            "message": "Document uploaded successfully",
            "task_id": task_id,
            "mode": mode,
            "file_name": file.filename,
            "s3_uri": s3_info["s3_uri"],
            "websocket_url": f"/ws/ingestion/{task_id}"
        }
    )


async def run_aws_step(task_id: str, step: str, func, *args):
    """
    Runs one blocking AWS call off the event loop. On failure the task is marked failed
    and the client gets a 502, since nothing will process the upload.
    """
    try:
        return await run_in_threadpool(func, *args)
    except (BotoCoreError, ClientError) as exc:
        logger.exception(f"{step} failed for task {task_id}")
        detail = f"{step} failed: {exc}"
        await run_in_threadpool(tasks.update_task, task_id, "failed", 0, detail)
        raise HTTPException(status_code=502, detail=detail)


@router.get("/tasks/{task_id}", dependencies=[Depends(verify_api_key)])
@limiter.exempt  # the dashboard polls this every 1.5s (40/minute) when its WebSocket drops
def get_task_status(task_id: str):
    """
    Current state of an ingestion task, as stored in the database.
    """
    try:
        task = tasks.get_task(task_id)
    except Exception:
        logger.exception("Could not read ingestion task")
        raise HTTPException(status_code=503, detail=TASK_STORE_UNAVAILABLE)
    if task is None:
        raise HTTPException(status_code=404, detail="Unknown task")
    return task


class TaskEvent(BaseModel):
    status: tasks.TaskStatus
    progress: int = Field(ge=0, le=100)
    message: Optional[str] = None
    data: Optional[Dict[str, Any]] = None


@router.post("/tasks/{task_id}/events", dependencies=[Depends(verify_api_key)])
def post_task_event(task_id: str, event: TaskEvent):
    """
    Progress callback for the AWS pipeline. It writes through the same path as the local
    worker, so GET /api/tasks and /ws/ingestion clients see AWS progress the same way.
    """
    try:
        publish_status(task_id, event.status, event.progress, event.message, event.data)
    except tasks.TaskNotFound:
        raise HTTPException(status_code=404, detail="Unknown task")
    except tasks.TaskAlreadyFinished:
        raise HTTPException(status_code=409, detail="Task already finished; its state is final.")
    except Exception:
        logger.exception("Could not record ingestion task event")
        raise HTTPException(status_code=503, detail=TASK_STORE_UNAVAILABLE)
    return tasks.get_task(task_id)
