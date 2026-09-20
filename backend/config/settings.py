import os
from functools import lru_cache
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Application settings
    APP_NAME: str = "AWS AI-Powered Investor Intelligence Platform"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    PORT: int = 8000
    HOST: str = "0.0.0.0"

    # AWS Configuration
    AWS_REGION: str = "us-east-1"
    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_SESSION_TOKEN: Optional[str] = None

    # Amazon S3
    S3_BUCKET_NAME: str = "investor-intelligence-reports"

    # AWS Step Functions
    STEP_FUNCTIONS_STATE_MACHINE_ARN: Optional[str] = None

    # Amazon Bedrock Models (strictly adhere to project directive)
    BEDROCK_TEXT_MODEL_ID: str = "anthropic.claude-3-haiku-20240307-v1:0"
    BEDROCK_EMBEDDING_MODEL_ID: str = "amazon.titan-embed-text-v1"
    BEDROCK_EMBEDDING_DIM: int = 1536

    # Amazon RDS PostgreSQL (with pgvector)
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/investor_intelligence"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # Local storage fallback for uploads
    LOCAL_DATA_DIR: str = "data"


@lru_cache()
def get_settings() -> Settings:
    return Settings()
