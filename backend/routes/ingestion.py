import asyncio
import logging
import uuid
from fastapi import APIRouter, BackgroundTasks, File, UploadFile, HTTPException, Request, Depends
from fastapi.responses import JSONResponse

from backend.ingestion.s3_upload import s3_uploader
from backend.ingestion.step_functions_trigger import step_functions_trigger
from backend.ingestion.document_parser import document_parser
from backend.rag.chunker import chunker
from backend.rag.kpi_extractor import kpi_extractor
from backend.vectorstore.pgvector_store import vector_store
from backend.config.security import limiter, verify_api_key
try:
    from backend.database.connection import SessionLocal
    from backend.database.models import FinancialMetric
except Exception:
    SessionLocal = None
    FinancialMetric = None

from backend.routes.websocket import ws_manager

logger = logging.getLogger("backend.routes.ingestion")
router = APIRouter()


async def process_document_pipeline(
    task_id: str,
    file_bytes: bytes,
    filename: str,
    s3_info: dict
):
    """
    Simulates / handles the local worker flow for Step Functions pipeline
    and streams status updates over WebSockets.
    """
    try:
        await ws_manager.broadcast_status(
            task_id=task_id,
            status="parsing",
            progress=30,
            message="Parsing financial document..."
        )

        # 1. Parse PDF
        full_text, meta = document_parser.parse_pdf_bytes(file_bytes, filename)
        company = meta.get("company", "Unknown Corp")
        year = meta.get("year", "2024")

        await ws_manager.broadcast_status(
            task_id=task_id,
            status="chunking_embedding",
            progress=55,
            message=f"Generating Titan embeddings & indexing in pgvector for {company} ({year})..."
        )

        # 2. Chunk text and save to pgvector
        chunks = chunker.chunk_text(
            text=full_text,
            company=company,
            year=year,
            document_id=s3_info.get("document_id", task_id)
        )
        vector_store.add_chunks(chunks, document_name=filename)

        await ws_manager.broadcast_status(
            task_id=task_id,
            status="extracting_kpis",
            progress=80,
            message="Extracting structured KPIs via Claude 3 Haiku..."
        )

        # 3. Extract KPIs via Claude 3 Haiku
        kpis = kpi_extractor.extract_kpis(
            document_text=full_text,
            company_hint=company,
            year_hint=year
        )

        await ws_manager.broadcast_status(
            task_id=task_id,
            status="saving_database",
            progress=92,
            message="Persisting metrics to PostgreSQL..."
        )

        # 4. Save structured metrics using user's database module
        import re
        from backend.database.save_metrics import save_metrics
        detected_yr = str(kpis.get("year") or year)
        int_year = int(re.sub(r'\D', '', detected_yr) or "2024")
        save_metrics(company=company, year=int_year, metrics=kpis)
        logger.info(f"Successfully saved metrics for {company} ({int_year})")

        await ws_manager.broadcast_status(
            task_id=task_id,
            status="completed",
            progress=100,
            message="Document ingestion and KPI extraction completed successfully!",
            data=kpis
        )

    except Exception as exc:
        logger.exception(f"Ingestion task {task_id} failed")
        # Driver errors can span many lines (SQL, parameters); clients get the first one.
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200]
        await ws_manager.broadcast_status(
            task_id=task_id,
            status="failed",
            progress=0,
            message=f"Ingestion failed: {reason}"
        )


@router.post("/upload", dependencies=[Depends(verify_api_key)])
@limiter.limit("10/minute")
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...)
):
    """
    Intake endpoint for raw 10-K/10-Q PDFs.
    Uploads to Amazon S3 and initiates the asynchronous processing pipeline.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF documents are supported.")

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    task_id = str(uuid.uuid4())

    # 1. Upload to S3
    s3_info = s3_uploader.upload_file_bytes(file_bytes=file_bytes, filename=file.filename)

    # 2. Trigger Step Functions execution
    step_functions_trigger.trigger_pipeline(
        task_id=task_id,
        s3_bucket=s3_info["s3_bucket"],
        s3_key=s3_info["s3_key"],
        filename=file.filename
    )

    # 3. Schedule background worker
    background_tasks.add_task(
        process_document_pipeline,
        task_id=task_id,
        file_bytes=file_bytes,
        filename=file.filename,
        s3_info=s3_info
    )

    return JSONResponse(
        status_code=200,
        content={
            "message": "Document uploaded successfully",
            "task_id": task_id,
            "file_name": file.filename,
            "s3_uri": s3_info["s3_uri"],
            "websocket_url": f"/ws/ingestion/{task_id}"
        }
    )
