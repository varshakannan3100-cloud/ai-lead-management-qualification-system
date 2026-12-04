"""Typed application configuration powered by Pydantic Settings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional `.env` file."""

    APP_NAME: str = Field(
        default="AI Lead Management System",
        min_length=1,
        description="Human-readable application name.",
    )
    APP_DESCRIPTION: str = Field(
        default=(
            "Backend API for AI-powered lead ingestion, qualification, "
            "and automated sales workflow orchestration."
        ),
        min_length=1,
        description="Application summary displayed in OpenAPI documentation.",
    )
    APP_VERSION: str = Field(
        default="1.0.0",
        min_length=1,
        description="Semantic version of the service.",
    )
    ENVIRONMENT: Literal["development", "production"] = Field(
        default="development",
        description="Active deployment environment.",
    )
    DEBUG: bool = Field(
        default=False,
        description="Enable FastAPI debug mode (use true only in local development).",
    )
    API_V1_PREFIX: str = Field(
        default="/api/v1",
        min_length=1,
        description="Base URL prefix reserved for versioned API routers.",
    )
    DATABASE_URL: str | None = Field(
        default=None,
        description="Optional PostgreSQL connection string (unused until Step 4).",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance or raise a readable configuration error."""
    try:
        return Settings()
    except ValidationError as exc:
        # Format field names and messages without echoing raw input values (protects secrets).
        details = "; ".join(
            f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        raise RuntimeError(f"Invalid application configuration: {details}") from exc
