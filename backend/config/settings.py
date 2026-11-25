import os
from functools import lru_cache
from typing import Optional
from pydantic import field_validator, model_validator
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
    # Amazon DynamoDB table holding task status in AWS mode (required when the ARN above is set)
    DYNAMODB_TASKS_TABLE: Optional[str] = None

    # LLM Provider: 'gemini' (Free Google AI Studio) or 'bedrock' (AWS Bedrock)
    LLM_PROVIDER: str = "gemini"
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL_ID: str = "gemini-2.5-flash"
    GEMINI_EMBEDDING_MODEL_ID: str = "gemini-embedding-001"

    # SEC EDGAR User-Agent (Free official SEC access requirement)
    SEC_EDGAR_USER_AGENT: str = "InvestorIntelligencePlatform research@investor-intelligence.com"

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

    # Security & Rate Limiting (Tier 3)
    API_KEY: Optional[str] = None
    ALLOWED_ORIGINS: str = "http://localhost:8000,http://127.0.0.1:8000"
    RATE_LIMIT_PER_MINUTE: str = "30/minute"

    # Observability (Tier 4)
    SENTRY_DSN: Optional[str] = None

    @field_validator("LLM_PROVIDER")
    @classmethod
    def _known_llm_provider(cls, value: str) -> str:
        provider = value.lower()
        if provider not in ("gemini", "bedrock"):
            raise ValueError(f"LLM_PROVIDER must be 'gemini' or 'bedrock', got {value!r}")
        return provider

    @model_validator(mode="after")
    def _aws_mode_has_a_tasks_table(self) -> "Settings":
        if self.STEP_FUNCTIONS_STATE_MACHINE_ARN and not self.DYNAMODB_TASKS_TABLE:
            raise ValueError("DYNAMODB_TASKS_TABLE must be set when STEP_FUNCTIONS_STATE_MACHINE_ARN is set: "
                             "AWS mode keeps task status in that DynamoDB table.")
        return self

    def get_cors_origins(self) -> list[str]:
        if not self.ALLOWED_ORIGINS or self.ALLOWED_ORIGINS.strip() == "*":
            return ["*"]
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]


@lru_cache()
def get_settings() -> Settings:
    return Settings()
