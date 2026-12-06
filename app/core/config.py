"""Typed application configuration powered by Pydantic Settings."""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_EXTERNAL_DEFAULT_ENV = Path.home() / ".config" / "a3-lead-management" / ".env"


def resolve_env_file_path() -> str:
    """Resolve `.env` location, preferring non-OneDrive paths when configured/present."""
    explicit = os.environ.get("APP_ENV_FILE")
    if explicit:
        return explicit
    try:
        if _EXTERNAL_DEFAULT_ENV.is_file():
            return str(_EXTERNAL_DEFAULT_ENV)
    except OSError:
        pass
    return ".env"


def _validate_postgres_url(value: str | None, field_name: str) -> str | None:
    """Validate optional PostgreSQL URL format without exposing credentials on error."""
    if value is None:
        return None
    stripped = value.strip()
    if stripped == "":
        return None
    allowed_prefixes = ("postgresql+psycopg://", "postgresql://")
    if not stripped.startswith(allowed_prefixes):
        raise ValueError(
            f"{field_name} must use a PostgreSQL scheme (postgresql+psycopg:// or postgresql://)."
        )
    return stripped


def _validate_http_url(value: str | None, field_name: str) -> str | None:
    """Validate optional HTTP/HTTPS URL and strip trailing slash."""
    if value is None:
        return None
    stripped = value.strip().rstrip("/")
    if stripped == "":
        return None
    if not stripped.startswith(("http://", "https://")):
        raise ValueError(f"{field_name} must start with http:// or https://.")
    return stripped


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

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

    # Database configuration (repr=False keeps credentials out of object repr/logs)
    DATABASE_URL: str | None = Field(
        default=None,
        repr=False,
        description="PostgreSQL connection string for the active environment.",
    )
    TEST_DATABASE_URL: str | None = Field(
        default=None,
        repr=False,
        description="Isolated PostgreSQL connection string used by automated tests.",
    )
    DB_POOL_SIZE: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Number of persistent connections maintained in the SQLAlchemy pool.",
    )
    DB_MAX_OVERFLOW: int = Field(
        default=10,
        ge=0,
        le=100,
        description="Maximum burst connections allowed above DB_POOL_SIZE.",
    )
    DB_POOL_TIMEOUT: int = Field(
        default=30,
        ge=1,
        le=300,
        description="Seconds to wait for an available connection from the pool.",
    )
    DB_POOL_PRE_PING: bool = Field(
        default=True,
        description="Verify pooled connections before checkout to recover after DB restarts.",
    )
    DB_ECHO: bool = Field(
        default=False,
        description="Log SQL statements (keep False outside low-level SQL debugging).",
    )
    DB_HOST_OVERRIDE: str | None = Field(
        default=None,
        description="Optional non-secret hostname override applied to DATABASE_URL (e.g. 'a3-lead-postgres' in Docker).",
    )
    TEST_DB_HOST_OVERRIDE: str | None = Field(
        default=None,
        description="Optional non-secret hostname override applied to TEST_DATABASE_URL.",
    )

    # Local Ollama LLM inference configuration (conservative defaults for ~8GB RAM laptop)
    OLLAMA_BASE_URL: str = Field(
        default="http://127.0.0.1:11434",
        min_length=1,
        description="Base URL of the local Ollama HTTP API.",
    )
    OLLAMA_MODEL: str = Field(
        default="qwen2.5:1.5b",
        min_length=1,
        max_length=100,
        description="Configured Ollama model tag used for lead qualification.",
    )
    OLLAMA_TIMEOUT_SECONDS: float = Field(
        default=60.0,
        ge=1.0,
        le=300.0,
        description="HTTP timeout in seconds for a single Ollama inference request.",
    )
    OLLAMA_TEMPERATURE: float = Field(
        default=0.1,
        ge=0.0,
        le=1.0,
        description="Low sampling temperature for deterministic structured extraction.",
    )
    OLLAMA_MAX_OUTPUT_TOKENS: int = Field(
        default=512,
        ge=64,
        le=2048,
        description="Maximum generated tokens per qualification response.",
    )
    OLLAMA_NUM_CTX: int = Field(
        default=2048,
        ge=512,
        le=8192,
        description="Context window size (tokens) to bound memory usage.",
    )

    # n8n automation & webhook integration settings (Step 8)
    N8N_WEBHOOK_URL: str | None = Field(
        default=None,
        description="Target n8n webhook URL for outbound lead automation events.",
    )
    N8N_WEBHOOK_SECRET: str | None = Field(
        default=None,
        repr=False,
        description="Authentication secret for outbound n8n webhook requests.",
    )
    N8N_CALLBACK_SECRET: str | None = Field(
        default=None,
        repr=False,
        description="Shared secret authenticating inbound n8n authorize/callback requests.",
    )
    N8N_CONNECT_TIMEOUT_SECONDS: float = Field(
        default=5.0,
        ge=0.5,
        le=30.0,
        description="TCP connection timeout in seconds for n8n webhook requests.",
    )
    N8N_READ_TIMEOUT_SECONDS: float = Field(
        default=15.0,
        ge=1.0,
        le=120.0,
        description="HTTP read timeout in seconds for n8n webhook responses.",
    )
    N8N_MAX_RETRY_ATTEMPTS: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Maximum bounded dispatch attempts per automation event.",
    )
    N8N_RETRY_BASE_DELAY_SECONDS: int = Field(
        default=30,
        ge=1,
        le=3600,
        description="Base delay in seconds for exponential retry backoff.",
    )
    N8N_DRY_RUN_MODE: bool = Field(
        default=True,
        description="Keep all notifications in dry-run simulation mode (no external outreach).",
    )
    AUTOMATION_REPLAY_WINDOW_SECONDS: int = Field(
        default=300,
        ge=30,
        le=3600,
        description="Maximum allowed timestamp age (seconds) on authenticated callbacks.",
    )
    EXTERNAL_CONTACT_ALLOWED_RECIPIENTS: str = Field(
        default="",
        description="Comma-separated allowlist for future test recipient verification.",
    )

    # Structured logging & readiness configuration (Step 9)
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Minimum log level emitted by application loggers.",
    )
    LOG_FORMAT: Literal["console", "json"] = Field(
        default="console",
        description="Log output format: readable 'console' for local dev or structured 'json'.",
    )
    READINESS_CHECK_TIMEOUT_SECONDS: float = Field(
        default=2.0,
        ge=0.2,
        le=10.0,
        description="Bounded timeout in seconds for each /ready dependency check.",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: str | None) -> str | None:
        """Ensure DATABASE_URL uses a valid PostgreSQL scheme when set."""
        return _validate_postgres_url(value, "DATABASE_URL")

    @field_validator("TEST_DATABASE_URL")
    @classmethod
    def validate_test_database_url(cls, value: str | None) -> str | None:
        """Ensure TEST_DATABASE_URL uses a valid PostgreSQL scheme when set."""
        return _validate_postgres_url(value, "TEST_DATABASE_URL")

    @field_validator("OLLAMA_BASE_URL")
    @classmethod
    def validate_ollama_base_url(cls, value: str) -> str:
        """Ensure OLLAMA_BASE_URL uses http/https and strip trailing slash."""
        validated = _validate_http_url(value, "OLLAMA_BASE_URL")
        if not validated:
            raise ValueError("OLLAMA_BASE_URL cannot be empty.")
        return validated

    @field_validator("N8N_WEBHOOK_URL")
    @classmethod
    def validate_n8n_webhook_url(cls, value: str | None) -> str | None:
        """Ensure N8N_WEBHOOK_URL uses http/https when configured."""
        return _validate_http_url(value, "N8N_WEBHOOK_URL")

    @model_validator(mode="after")
    def apply_database_host_overrides(self) -> "Settings":
        """Allow non-secret container hostname overrides without duplicating credential files."""
        if self.DATABASE_URL and self.DB_HOST_OVERRIDE:
            target_host = self.DB_HOST_OVERRIDE.strip()
            if target_host:
                parsed = make_url(self.DATABASE_URL)
                self.DATABASE_URL = parsed.set(host=target_host).render_as_string(
                    hide_password=False
                )
        if self.TEST_DATABASE_URL and self.TEST_DB_HOST_OVERRIDE:
            target_test_host = self.TEST_DB_HOST_OVERRIDE.strip()
            if target_test_host:
                parsed_test = make_url(self.TEST_DATABASE_URL)
                self.TEST_DATABASE_URL = parsed_test.set(host=target_test_host).render_as_string(
                    hide_password=False
                )
        return self

    def require_database_url(self) -> str:
        """Return DATABASE_URL or raise a clear error when missing."""
        if not self.DATABASE_URL:
            raise RuntimeError(
                "DATABASE_URL is not configured. Set DATABASE_URL in your environment or .env file."
            )
        return self.DATABASE_URL


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance or raise a readable configuration error."""
    env_file = resolve_env_file_path()
    try:
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        # Format field names and messages without echoing raw input values (protects secrets).
        details = "; ".join(
            f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        raise RuntimeError(f"Invalid application configuration: {details}") from exc
