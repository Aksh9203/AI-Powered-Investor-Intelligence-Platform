import sys
from pathlib import Path

from sqlalchemy import text

if __package__ in (None, ""):
    # Run as `python backend/database/create_table.py` (README step 3): import from the repo root.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.database.postgres_sql import get_engine, create_database

def create_tables() -> None:
    engine = get_engine()

    # Enable pgvector extension on the RDS instance
    enable_pgvector_query = "CREATE EXTENSION IF NOT EXISTS vector;"

    # Table for unstructured vector embeddings
    create_embeddings_query = """
    CREATE TABLE IF NOT EXISTS document_embeddings (
        id SERIAL PRIMARY KEY,
        document_name VARCHAR(255),
        chunk_text TEXT,
        chunk_metadata JSONB,
        embedding vector(1536),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """

    # Normalized Table for structured financial metrics
    create_metrics_query = """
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
    """

    with engine.begin() as connection:
        connection.execute(text(enable_pgvector_query))
        connection.execute(text(create_embeddings_query))
        connection.execute(text(create_metrics_query))

    print("PostgreSQL tables and pgvector extension created successfully.")

if __name__ == "__main__":
    create_database()
    create_tables()