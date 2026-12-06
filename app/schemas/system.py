"""System, health, and readiness response schemas."""

from typing import Literal

from pydantic import BaseModel, Field


class RootResponse(BaseModel):
    """Response payload returned by the root endpoint (`GET /`)."""

    message: str = Field(description="Welcome message with the application name.")
    version: str = Field(description="Current API version.")
    status: str = Field(description="Current operational state of the service.")


class HealthResponse(BaseModel):
    """Response payload returned by the lightweight liveness check (`GET /health`)."""

    status: str = Field(description="Health probe status.")
    application: str = Field(description="Configured application name.")


class DependencyReadiness(BaseModel):
    """Sanitized status of an individual backend dependency."""

    status: Literal["up", "unavailable", "unconfigured"] = Field(
        description="Current reachability state of the dependency."
    )
    essential: bool = Field(
        description="Whether this dependency is required for core API readiness (503 if down)."
    )
    latency_ms: float | None = Field(
        default=None,
        description="Measured dependency probe latency in milliseconds.",
    )
    detail: str | None = Field(
        default=None,
        description="Non-sensitive status summary (never contains credentials or URLs).",
    )


class ReadinessResponse(BaseModel):
    """Response payload returned by the dependency readiness endpoint (`GET /ready`)."""

    status: Literal["ready", "degraded", "not_ready"] = Field(
        description=(
            "'ready' when PostgreSQL and configured optional dependencies are up; "
            "'degraded' when PostgreSQL is up but Ollama or n8n is unavailable; "
            "'not_ready' when PostgreSQL is unavailable (HTTP 503)."
        )
    )
    application: str = Field(description="Configured application name.")
    dependencies: dict[str, DependencyReadiness] = Field(
        description="Per-dependency readiness results for PostgreSQL, Ollama, and n8n."
    )
