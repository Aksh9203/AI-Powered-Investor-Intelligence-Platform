import logging
import os
from contextlib import asynccontextmanager
from typing import List, Dict, Any
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

from backend.config.settings import get_settings
from backend.config.security import apply_default_rate_limit, limiter, verify_api_key
from backend.tools.ticker_tool import POPULAR_INDEX, normalize_company_name
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from backend.routes import (
    ingestion_router,
    chat_router,
    websocket_router
)

# Configure structured logging (Tier 4 observability)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s]: %(message)s"
)
logger = logging.getLogger("backend.app")
settings = get_settings()

# Optional error reporting to Sentry when SENTRY_DSN is set (Tier 4)
if getattr(settings, "SENTRY_DSN", None):
    try:
        import sentry_sdk
        sentry_sdk.init(
            dsn=settings.SENTRY_DSN,
            traces_sample_rate=1.0,
            profiles_sample_rate=1.0,
            environment=settings.ENVIRONMENT,
        )
        logger.info("Sentry centralized observability initialized successfully.")
    except Exception as sentry_err:
        logger.warning(f"Could not initialize Sentry: {sentry_err}")

templates = Jinja2Templates(directory="frontend/templates")

SAMPLE_METRICS = [
    {
        "id": 1,
        "company": "Tesla",
        "year": "2023",
        "revenue": "$96.77B",
        "net_income": "$14.97B",
        "operating_income": "$8.89B",
        "cash_flow": "$13.26B",
        "total_assets": "$106.62B",
        "total_liabilities": "$43.01B",
        "risk_factors": [
            "Supply chain disruptions and lithium cost volatility",
            "Intense competitive pressures in global EV and autonomous markets"
        ],
        "growth_drivers": [
            "Ramp-up of Cybertruck and next-generation vehicle architecture",
            "Expansion of Megapack energy storage manufacturing capacity"
        ]
    },
    {
        "id": 2,
        "company": "Apple",
        "year": "2023",
        "revenue": "$383.29B",
        "net_income": "$96.99B",
        "operating_income": "$114.30B",
        "cash_flow": "$110.54B",
        "total_assets": "$352.58B",
        "total_liabilities": "$290.44B",
        "risk_factors": [
            "Dependence on third-party manufacturing and global supply chains",
            "Regulatory scrutiny on App Store commissions and platform policies"
        ],
        "growth_drivers": [
            "Record growth in Services ecosystem (AppleCare, Cloud, Payments)",
            "Expansion into spatial computing with Apple Vision Pro"
        ]
    },
    {
        "id": 3,
        "company": "Microsoft",
        "year": "2023",
        "revenue": "$211.91B",
        "net_income": "$72.36B",
        "operating_income": "$88.52B",
        "cash_flow": "$87.58B",
        "total_assets": "$411.98B",
        "total_liabilities": "$205.75B",
        "risk_factors": [
            "Substantial capital expenditure commitments for AI supercomputing infrastructure",
            "Complex cybersecurity threats targeting enterprise cloud tenants"
        ],
        "growth_drivers": [
            "Integration of generative AI Copilots across Microsoft 365 and GitHub",
            "Market share gains in Azure AI cloud workloads"
        ]
    },
    {
        "id": 4,
        "company": "Alphabet",
        "ticker": "GOOGL",
        "year": "2023",
        "revenue": "$307.39B",
        "net_income": "$73.80B",
        "operating_income": "$84.29B",
        "cash_flow": "$101.75B",
        "total_assets": "$402.39B",
        "total_liabilities": "$119.50B",
        "risk_factors": [
            "Ad revenue exposure to cyclical macroeconomic advertising spend",
            "Antitrust regulatory litigation in search distribution and ad tech"
        ],
        "growth_drivers": [
            "Google Cloud annualized revenue run-rate exceeding $36B with expanding operating margins",
            "Gemini multimodal AI model integration across Google Search, Workspace, and Android ecosystem"
        ]
    }
]


def check_database_connection() -> bool:
    """Safe check for database connectivity: DynamoDB tables when configured, else Postgres."""
    try:
        current = get_settings()
        if current.DYNAMODB_METRICS_TABLE or current.DYNAMODB_CHUNKS_TABLE:
            if current.DYNAMODB_METRICS_TABLE:
                from backend.database.dynamodb_metrics import get_metrics_store
                get_metrics_store(current.DYNAMODB_METRICS_TABLE).check_connection()
            if current.DYNAMODB_CHUNKS_TABLE:
                from backend.vectorstore.dynamodb_store import get_chunks_store
                get_chunks_store(current.DYNAMODB_CHUNKS_TABLE).check_connection()
            return True

        from backend.database.postgres_sql import get_engine
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def fetch_metrics() -> List[Dict[str, Any]]:
    """
    Fetches latest metrics per company/year using user's database.metrics module.
    Falls back to benchmark sample records if database is empty or offline.
    Each row's "source" is "database" or "sample", so callers can tell them apart.
    """
    try:
        from backend.database.metrics import get_metrics
        rows = get_metrics()
        if rows:
            return [_labelled(row, "database") for row in rows]
    except Exception as exc:
        logger.warning(f"Could not load metrics from DB ({exc}). Using benchmark sample data.")

    return [_labelled(row, "sample") for row in SAMPLE_METRICS]


def _labelled(row: Dict[str, Any], source: str) -> Dict[str, Any]:
    """The row plus its source and its ticker from the offline index of well-known companies ("" when unknown)."""
    entry = POPULAR_INDEX.get(normalize_company_name(row.get("company") or ""))
    return {**row, "ticker": row.get("ticker") or (entry["ticker"] if entry else ""), "source": source}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application startup and shutdown events.
    The engine's first successful connection creates the tables, now or whenever the database comes up.
    """
    logger.info("Initializing Investor Intelligence Platform...")
    logger.info(f"Target AWS Region: {settings.AWS_REGION}")
    logger.info(f"Gemini Text Model: {settings.GEMINI_MODEL_ID}")
    logger.info(f"Gemini Embedding Model: {settings.GEMINI_EMBEDDING_MODEL_ID}")
    logger.info(f"S3 Bucket: {settings.S3_BUCKET_NAME}")

    if check_database_connection():
        logger.info("Database reachable.")
    else:
        logger.warning(
            "Database not currently reachable or awaiting custom setup. App running in development fallback mode."
        )

    yield

    logger.info("Shutting down Investor Intelligence Platform...")


app = FastAPI(
    title=settings.APP_NAME,
    description="Ingests 10-K filings, extracts KPIs and answers questions over them. Runs locally, or with an AWS Step Functions pipeline for ingestion.",
    version="1.0.0",
    lifespan=lifespan,
    dependencies=[Depends(apply_default_rate_limit)]
)

# Rate limiting state and handler (Tier 3)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)



@app.middleware("http")
async def refuse_oversized_uploads(request: Request, call_next):
    """
    Starlette writes a whole multipart body to a temporary file before /api/upload can check its size,
    so refuse one whose Content-Length is already over the limit. The 1 MB margin covers the multipart
    framing; the route still enforces the exact limit, including for a body sent without Content-Length.
    """
    from backend.routes.ingestion import MAX_UPLOAD_BYTES
    length = request.headers.get("content-length", "")
    if request.url.path == "/api/upload" and length.isdigit() and int(length) > MAX_UPLOAD_BYTES + 2**20:
        return JSONResponse(status_code=413,
                            content={"detail": f"File is larger than the {MAX_UPLOAD_BYTES // 2**20} MB upload limit."})
    return await call_next(request)


# CORS configuration (Tier 3 security), added last so it also wraps the 413 above
cors_origins = settings.get_cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    # With credentials Starlette echoes the caller's Origin instead of "*", so a wildcard never gets them.
    allow_credentials=cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files for frontend UI
if os.path.exists("frontend/static"):
    app.mount("/static", StaticFiles(directory="frontend/static"), name="static")

# Register API Routers (strictly adhering to instructions.md)
app.include_router(ingestion_router, prefix="/api", tags=["Ingestion"])
app.include_router(chat_router, prefix="/api", tags=["Chat"])
app.include_router(chat_router, tags=["Chat"])
app.include_router(websocket_router, tags=["WebSockets"])


@app.get("/", response_class=HTMLResponse)
@limiter.exempt
def render_dashboard(request: Request):
    """
    Renders the investor intelligence platform dashboard UI.
    """
    metrics = fetch_metrics()
    companies = set(m["company"] for m in metrics)

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "metrics": metrics,
            "total_companies": len(companies),
            "total_reports": len(metrics),
            "metrics_source": metrics[0]["source"]
        }
    )


@app.get("/api/metrics", dependencies=[Depends(verify_api_key)])
def get_metrics():
    """
    Returns latest structured metrics in JSON.
    """
    metrics = fetch_metrics()
    return JSONResponse(content=metrics)


@app.get("/health")
@limiter.exempt
def health_check():
    """
    Service health check endpoint.
    """
    db_ok = check_database_connection()
    return {
        "status": "healthy",
        "service": settings.APP_NAME,
        "database_connected": db_ok,
        "aws_region": settings.AWS_REGION,
        "llm_model": settings.GEMINI_MODEL_ID
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.app:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG
    )
