import logging
import sys
from pathlib import Path

from sqlalchemy import text

if __package__ in (None, ""):
    # Run as `python backend/database/create_table.py` (README step 3): import from the repo root.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.database.postgres_sql import get_engine, create_database

logger = logging.getLogger("backend.database")

SCHEMA = [
    # Serializes schema setup across worker processes: concurrent CREATE ... IF NOT EXISTS can still collide.
    "SELECT pg_advisory_xact_lock(hashtext('investor_intelligence_schema'));",
    # Enable pgvector extension on the RDS instance
    "CREATE EXTENSION IF NOT EXISTS vector;",
    # Table for unstructured vector embeddings
    """
    CREATE TABLE IF NOT EXISTS document_embeddings (
        id SERIAL PRIMARY KEY,
        document_name VARCHAR(255),
        chunk_text TEXT,
        chunk_metadata JSONB,
        embedding vector(1536),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """,
    # Normalized Table for structured financial metrics
    """
    CREATE TABLE IF NOT EXISTS financial_metrics (
        id SERIAL PRIMARY KEY,
        company VARCHAR(100),
        year VARCHAR(10),
        revenue NUMERIC,
        net_income NUMERIC,
        operating_income NUMERIC,
        cash_flow NUMERIC,
        total_assets NUMERIC,
        total_liabilities NUMERIC,
        risk_factors JSONB,
        growth_drivers JSONB,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """,
    # Persisted ingestion task state (backend/database/tasks.py)
    """
    CREATE TABLE IF NOT EXISTS ingestion_tasks (
        task_id TEXT PRIMARY KEY,
        filename TEXT,
        status TEXT NOT NULL,
        progress INT NOT NULL,
        message TEXT,
        data JSONB,
        mode TEXT NOT NULL,
        execution_arn TEXT,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
]


def create_schema_on_first_connect(dbapi_connection, connection_record) -> None:
    """Engine first_connect listener: runs once per engine, on its first successful connection."""
    cursor = dbapi_connection.cursor()
    try:
        for statement in SCHEMA:
            cursor.execute(statement)
        dbapi_connection.commit()
    except Exception as exc:
        # Never fail the caller's connection over schema setup, e.g. when pgvector isn't installed.
        dbapi_connection.rollback()
        logger.warning(f"Could not auto-create tables: {exc}")
    finally:
        cursor.close()


def create_tables() -> None:
    with get_engine().begin() as connection:
        for statement in SCHEMA:
            connection.execute(text(statement))

    print("PostgreSQL tables and pgvector extension created successfully.")

if __name__ == "__main__":
    create_database()
    create_tables()
