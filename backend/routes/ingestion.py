import logging
import threading
import uuid
from anyio import from_thread
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, BackgroundTasks, File, UploadFile, HTTPException, Request, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.ingestion.s3_upload import s3_uploader
from backend.ingestion.step_functions_trigger import step_functions_trigger
from backend.ingestion.document_parser import document_parser
from backend.ingestion import pipeline
from backend.vectorstore.pgvector_store import vector_store
from backend.config.security import limiter, verify_api_key
from backend.database import tasks
from backend.routes.websocket import ws_manager
from backend.tools.sec_edgar_tool import sec_edgar_tool
from backend.tools.ticker_tool import ticker_tool

logger = logging.getLogger("backend.routes.ingestion")
router = APIRouter()

MAX_UPLOAD_BYTES = 50 * 2**20  # the dashboard's upload modal promises 50MB
HEARTBEAT_SECONDS = 60  # well inside tasks.LOCAL_STALE_AFTER
# 2 hours of beats, as tasks.STALE_AFTER: a run stuck longer, say on a Gemini call with no timeout, then reads as failed
MAX_HEARTBEATS = 120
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
    stopped = threading.Event()

    def heartbeat():
        # Steps like a long Gemini call report nothing for minutes; this shows the run is still alive.
        for _ in range(MAX_HEARTBEATS):
            if stopped.wait(HEARTBEAT_SECONDS):
                return
            try:
                tasks.touch(task_id)
            except Exception as exc:
                logger.warning(f"Could not record a heartbeat for task {task_id}: {exc}")

    threading.Thread(target=heartbeat, daemon=True).start()

    def report(status, new_progress, message, data=None):
        nonlocal progress
        progress = new_progress
        publish_status(task_id, status, progress, message, data)

    try:
        report("parsing", 10, "Parsing financial document...")

        # 1. Parse PDF
        full_text, meta = document_parser.parse_document_bytes(file_bytes, filename)

        report("extracting_kpis", 30, "Extracting structured KPIs...")

        # 2. Extract KPIs first: the LLM's company and year label the chunks and the metrics row
        kpis = pipeline.extract_kpis(full_text, meta)
        company, year = kpis["company"], int(kpis["year"])

        report("chunking_embedding", 55, f"Generating embeddings & indexing in pgvector for {company} ({year})...")

        # 3. Chunk text and save to pgvector
        chunks = pipeline.chunk(full_text, kpis, s3_info.get("document_id", task_id))
        vector_store.add_chunks(chunks, document_name=filename)

        report("saving_database", 90, "Persisting metrics to PostgreSQL...")

        # 4. Save structured metrics using user's database module
        from backend.database.save_metrics import save_metrics
        save_metrics(company=company, year=year, metrics=kpis)
        logger.info(f"Successfully saved metrics for {company} ({year})")

        report("completed", 100, "Document ingestion and KPI extraction completed successfully!", kpis)

    except Exception as exc:
        logger.exception(f"Ingestion task {task_id} failed")
        publish_status(task_id, "failed", progress, f"Ingestion failed: {pipeline.failure_reason(exc)}")
    finally:
        stopped.set()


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

    # Starlette spools the upload to disk; reading one byte past the limit keeps memory bounded.
    file_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413,
                            detail=f"File is larger than the {MAX_UPLOAD_BYTES // 2**20} MB upload limit.")
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    return JSONResponse(status_code=200, content=await start_ingestion(background_tasks, file_bytes, file.filename))


async def start_ingestion(background_tasks: BackgroundTasks, file_bytes: bytes, filename: str) -> dict:
    """
    Records a queued task, stores the file and starts processing: in this app (local mode) or
    on Step Functions (AWS mode). Shared by uploads and company searches. Returns the response body.
    """
    task_id = str(uuid.uuid4())
    mode = "aws" if step_functions_trigger.state_machine_arn else "local"

    # 1. Record the task first: progress lives in the database, so without it the upload can't be tracked
    try:
        await run_in_threadpool(tasks.create_task, task_id, filename, mode)
    except Exception:
        logger.exception("Could not create ingestion task")
        raise HTTPException(status_code=503, detail=TASK_STORE_UNAVAILABLE)

    if mode == "local":
        # 2. Keep the file on local disk and process it in this app
        s3_info = s3_uploader.save_local(file_bytes, filename)
        background_tasks.add_task(
            process_document_pipeline,
            task_id=task_id,
            file_bytes=file_bytes,
            filename=filename,
            s3_info=s3_info
        )
    else:
        # 2. AWS mode: the state machine does the work and records progress on the task in DynamoDB
        content_type = "text/html" if filename.lower().endswith((".htm", ".html")) else "application/pdf"
        s3_info = await run_aws_step(task_id, "S3 upload", s3_uploader.upload_file_bytes, file_bytes, filename, content_type)
        execution = await run_aws_step(
            task_id, "Step Functions start_execution", step_functions_trigger.trigger_pipeline,
            task_id, s3_info["s3_bucket"], s3_info["s3_key"], filename
        )
        await run_in_threadpool(tasks.set_execution, task_id, execution["execution_arn"], s3_info["s3_key"])

    return {
        "message": "Document uploaded successfully",
        "task_id": task_id,
        "mode": mode,
        "file_name": filename,
        "s3_uri": s3_info["s3_uri"],
        "websocket_url": f"/ws/ingestion/{task_id}"
    }


class CompanySearch(BaseModel):
    company: str


@router.post("/ingest/company", dependencies=[Depends(verify_api_key)])
@limiter.limit("10/minute")
async def ingest_company(request: Request, background_tasks: BackgroundTasks, body: CompanySearch):
    """
    Finds the company's newest 10-K on SEC EDGAR and ingests it like an upload. When that company
    and fiscal year are already saved, returns them without downloading or calling Gemini.
    """
    query = body.company.strip()
    if not 1 <= len(query) <= 100:
        raise HTTPException(status_code=400, detail="Enter a company name or ticker (up to 100 characters).")

    resolution = await run_in_threadpool(ticker_tool.resolve, query)
    if not resolution.get("cik"):
        # resolve() swallows network errors, so check the ticker list before calling the name unknown
        if await run_in_threadpool(ticker_tool._fetch_sec_tickers) is None:
            raise HTTPException(status_code=502, detail="SEC EDGAR is unavailable right now")
        raise HTTPException(status_code=404, detail=f'Could not find a US-listed company called "{query}".')

    found = await run_in_threadpool(sec_edgar_tool.fetch_recent_10k_filings, query, 1)
    if not found.get("success"):
        raise HTTPException(status_code=502, detail=f"SEC EDGAR is unavailable right now ({found.get('error')})")
    if not found.get("filings"):
        raise HTTPException(status_code=404, detail=f"{resolution['company']} has no 10-K on SEC EDGAR. "
                                                    "Foreign companies file a 20-F, which this app can't read yet.")
    filing = found["filings"][0]
    year = int(filing["year"])
    filename = f"{resolution['ticker']}_{year}_10k.htm"

    saved = await run_in_threadpool(saved_metrics_for, resolution, year, filename)
    if saved:
        return {"status": "exists", "company": saved["company"], "year": int(saved["year"])}

    content = await run_in_threadpool(sec_edgar_tool.download_filing_content, filing["url"])
    if not content:
        raise HTTPException(status_code=502, detail="Could not download the 10-K from SEC EDGAR.")

    started = await start_ingestion(background_tasks, content, filename)
    return {**started, "status": "started", "company": resolution["company"], "year": year}


def saved_metrics_for(resolution: dict, year: int, filename: str):
    """
    The saved metrics row for this filing, or None. A database outage counts as not saved. Matches the
    company and EDGAR's report-date year, or else the company and year this filing's chunks were saved
    under: Gemini reads the fiscal year off the 10-K, and retailers name it by the year it starts.
    """
    try:
        from backend.database.metrics import get_metrics
        rows = get_metrics()
        label = vector_store.label_for(filename)
    except Exception as exc:
        logger.warning(f"Could not check saved metrics, ingesting anyway: {exc}")
        return None
    by_year = (r for r in ticker_tool.rows_for_company(resolution, rows) if str(r.get("year")) == str(year))  # year is VARCHAR(10)
    by_file = (r for r in rows if label and (r.get("company"), str(r.get("year"))) == label)
    return next(by_year, None) or next(by_file, None)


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
