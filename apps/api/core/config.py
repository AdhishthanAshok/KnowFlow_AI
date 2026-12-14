"""Application settings loaded from environment variables via Pydantic v2 BaseSettings."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application configuration with safe defaults and no hardcoded secrets."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application & FastAPI
    APP_NAME: str = "KnowFlow AI"
    APP_ENV: Literal["development", "test", "staging", "production"] = "development"
    APP_DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    CORS_ORIGINS: str = "http://localhost:3000"

    # Authentication & JWT
    JWT_SECRET_KEY: SecretStr = Field(default=SecretStr(""))
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # PostgreSQL 16 + pgvector
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "knowflow"
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: SecretStr = Field(default=SecretStr(""))
    DATABASE_URL: SecretStr | None = None
    TEST_DATABASE_URL: SecretStr | None = None

    # Redis & ARQ Background Worker
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_URL: SecretStr | None = None
    ARQ_MAX_TRIES: int = 3
    ARQ_JOB_TIMEOUT_SECONDS: int = 120

    # Object Storage Adapter
    STORAGE_BACKEND: Literal["local", "s3"] = "local"
    LOCAL_STORAGE_PATH: str = "./storage"
    S3_BUCKET_NAME: str = "knowflow-documents-dev"
    S3_KEY_PREFIX: str = ""
    S3_REGION: str = ""
    AWS_REGION: str = ""
    AWS_DEFAULT_REGION: str = ""
    S3_ENDPOINT_URL: str = ""
    AWS_ACCESS_KEY_ID: SecretStr = Field(default=SecretStr(""))
    AWS_SECRET_ACCESS_KEY: SecretStr = Field(default=SecretStr(""))

    # Embeddings & LLM Providers
    EMBEDDING_PROVIDER: Literal["local", "gemini"] = "local"
    LOCAL_EMBEDDING_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_DIMENSION: int = 384

    LLM_PROVIDER: Literal["mock", "gemini"] = "mock"
    GEMINI_API_KEY: SecretStr = Field(default=SecretStr(""))
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_EMBEDDING_MODEL: str = "text-embedding-004"
    LLM_REQUEST_TIMEOUT_SECONDS: int = 30

    # Bounded Agent Workflow Guardrails
    WORKFLOW_MAX_STEPS: int = 6
    WORKFLOW_TOKEN_BUDGET: int = 16000

    # Health probe timeout
    HEALTHCHECK_TIMEOUT_SECONDS: float = 2.0

    @model_validator(mode="after")
    def validate_production_secrets(self) -> Settings:
        """Ensure critical secrets are explicitly configured in production."""
        if self.APP_ENV == "production":
            jwt_secret = self.JWT_SECRET_KEY.get_secret_value().strip()
            if not jwt_secret or jwt_secret.startswith("replace-with-"):
                raise ValueError("JWT_SECRET_KEY must be set to a strong secret in production.")
        return self

    @property
    def has_gemini_api_key(self) -> bool:
        """Return True when a non-empty GEMINI_API_KEY is configured."""
        return bool(self.GEMINI_API_KEY.get_secret_value().strip())

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS_ORIGINS into a clean list."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def effective_s3_region(self) -> str:
        """Resolve AWS/S3 region from S3_REGION, AWS_REGION, AWS_DEFAULT_REGION, or ap-south-1."""
        for candidate in (self.S3_REGION, self.AWS_REGION, self.AWS_DEFAULT_REGION):
            cleaned = candidate.strip()
            if cleaned:
                return cleaned
        return "ap-south-1"

    @property
    def effective_database_url(self) -> str:
        """Return configured DATABASE_URL or assemble an asyncpg DSN from Postgres fields."""
        if self.DATABASE_URL is not None:
            raw_url = self.DATABASE_URL.get_secret_value().strip()
            if raw_url:
                return raw_url
        user = quote_plus(self.POSTGRES_USER)
        password = quote_plus(self.POSTGRES_PASSWORD.get_secret_value())
        auth = f"{user}:{password}" if password else user
        return f"postgresql+asyncpg://{auth}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def effective_redis_url(self) -> str:
        """Return configured REDIS_URL or assemble a Redis URL from host/port/db fields."""
        if self.REDIS_URL is not None:
            raw_url = self.REDIS_URL.get_secret_value().strip()
            if raw_url:
                return raw_url
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
