from functools import cache

from dotenv import load_dotenv
from sqlalchemy import create_engine, event, make_url, text
from sqlalchemy.engine import URL

from backend.config.settings import get_settings

# Also exports .env to os.environ for readers outside Settings (gemini_client's GEMINI_API_KEY fallback, boto3's own AWS_* lookup).
load_dotenv()


def _database_url() -> URL:
    """DATABASE_URL, with a bare postgresql:// mapped to psycopg2 (SQLAlchemy 2.1 would pick psycopg 3)."""
    url = make_url(get_settings().DATABASE_URL)
    return url.set(drivername="postgresql+psycopg2") if url.drivername == "postgresql" else url


@cache
def get_engine():
    """The app's one engine and connection pool for DATABASE_URL. Its first successful connection creates the schema."""
    from backend.database.create_table import create_schema_on_first_connect  # create_table imports this module

    settings = get_settings()
    # pre_ping: pooled connections die when RDS stops or restarts; test each one before handing it out.
    engine = create_engine(_database_url(), pool_pre_ping=True,
                           pool_size=settings.DB_POOL_SIZE, max_overflow=settings.DB_MAX_OVERFLOW)
    event.listen(engine, "first_connect", create_schema_on_first_connect)
    return engine


def create_database() -> None:
    """Create DATABASE_URL's database if it does not exist, via the server's 'postgres' database."""
    url = _database_url()
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            if conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database}).scalar():
                print(f"Database '{url.database}' already exists.")
            else:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
                print(f"Database '{url.database}' created successfully.")
    finally:
        admin.dispose()
