"""Bounded non-intrusive dependency readiness checks for PostgreSQL, Ollama, and n8n."""

import logging
import time
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text

from app.core.config import Settings
from app.core.logging import get_request_id, log_event
from app.db.session import get_engine
from app.schemas.system import DependencyReadiness, ReadinessResponse

logger = logging.getLogger("app.services.readiness")


def _outbound_headers() -> dict[str, str]:
    req_id = get_request_id()
    return {"X-Request-ID": req_id} if req_id else {}


def check_postgres_readiness(settings: Settings) -> DependencyReadiness:
    """Verify PostgreSQL connectivity via a lightweight SELECT 1 probe."""
    start = time.perf_counter()
    if not settings.DATABASE_URL:
        return DependencyReadiness(
            status="unavailable",
            essential=True,
            latency_ms=0.0,
            detail="Database configuration is missing.",
        )

    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return DependencyReadiness(
            status="up",
            essential=True,
            latency_ms=latency_ms,
            detail="PostgreSQL connection verified.",
        )
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        log_event(
            logger,
            logging.WARNING,
            "readiness.dependency_unavailable",
            f"PostgreSQL readiness probe failed ({type(exc).__name__}).",
            error_code="DATABASE_UNAVAILABLE",
        )
        return DependencyReadiness(
            status="unavailable",
            essential=True,
            latency_ms=latency_ms,
            detail="PostgreSQL connectivity check failed.",
        )


def check_ollama_readiness(settings: Settings) -> DependencyReadiness:
    """Verify Ollama HTTP availability without triggering inference or loading models."""
    start = time.perf_counter()
    timeout_s = settings.READINESS_CHECK_TIMEOUT_SECONDS
    timeout = httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5))

    try:
        with httpx.Client(base_url=settings.OLLAMA_BASE_URL, timeout=timeout) as client:
            response = client.get("/api/tags", headers=_outbound_headers())
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        if response.status_code != 200:
            log_event(
                logger,
                logging.WARNING,
                "readiness.dependency_unavailable",
                f"Ollama readiness probe returned HTTP {response.status_code}.",
                error_code="OLLAMA_UNAVAILABLE",
            )
            return DependencyReadiness(
                status="unavailable",
                essential=False,
                latency_ms=latency_ms,
                detail="Ollama API returned a non-200 status.",
            )

        model_note = "Ollama service reachable."
        try:
            models = response.json().get("models", [])
            if isinstance(models, list):
                names = {m.get("name") for m in models if isinstance(m, dict) and m.get("name")}
                target = settings.OLLAMA_MODEL
                if target in names or (":" not in target and f"{target}:latest" in names):
                    model_note = "Ollama reachable with configured model available."
                else:
                    model_note = "Ollama reachable; configured model tag not listed."
        except ValueError:
            pass

        return DependencyReadiness(
            status="up",
            essential=False,
            latency_ms=latency_ms,
            detail=model_note,
        )
    except httpx.HTTPError as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        log_event(
            logger,
            logging.WARNING,
            "readiness.dependency_unavailable",
            f"Ollama readiness probe failed ({type(exc).__name__}).",
            error_code="OLLAMA_UNAVAILABLE",
        )
        return DependencyReadiness(
            status="unavailable",
            essential=False,
            latency_ms=latency_ms,
            detail="Ollama service is unreachable.",
        )


def _extract_safe_health_origin(webhook_url: str) -> str | None:
    parsed = urlsplit(webhook_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    port_part = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port_part}"


def check_n8n_readiness(settings: Settings) -> DependencyReadiness:
    """Verify n8n /healthz availability with bounded timeout when configured."""
    if not settings.N8N_WEBHOOK_URL:
        return DependencyReadiness(
            status="unconfigured",
            essential=False,
            detail="n8n webhook URL is not configured.",
        )

    origin = _extract_safe_health_origin(settings.N8N_WEBHOOK_URL)
    if not origin:
        return DependencyReadiness(
            status="unavailable",
            essential=False,
            detail="Configured n8n URL cannot be parsed safely.",
        )

    start = time.perf_counter()
    timeout_s = settings.READINESS_CHECK_TIMEOUT_SECONDS
    timeout = httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5))

    try:
        with httpx.Client(base_url=origin, timeout=timeout) as client:
            response = client.get("/healthz", headers=_outbound_headers())
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        if response.status_code == 200:
            return DependencyReadiness(
                status="up",
                essential=False,
                latency_ms=latency_ms,
                detail="n8n health endpoint reachable.",
            )
        log_event(
            logger,
            logging.WARNING,
            "readiness.dependency_unavailable",
            f"n8n readiness probe returned HTTP {response.status_code}.",
            error_code="N8N_UNAVAILABLE",
        )
        return DependencyReadiness(
            status="unavailable",
            essential=False,
            latency_ms=latency_ms,
            detail="n8n health endpoint returned a non-200 status.",
        )
    except httpx.HTTPError as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        log_event(
            logger,
            logging.WARNING,
            "readiness.dependency_unavailable",
            f"n8n readiness probe failed ({type(exc).__name__}).",
            error_code="N8N_UNAVAILABLE",
        )
        return DependencyReadiness(
            status="unavailable",
            essential=False,
            latency_ms=latency_ms,
            detail="n8n service is unreachable.",
        )


def evaluate_readiness(settings: Settings) -> ReadinessResponse:
    """Evaluate all system dependencies and determine overall readiness status."""
    postgres_status = check_postgres_readiness(settings)
    ollama_status = check_ollama_readiness(settings)
    n8n_status = check_n8n_readiness(settings)

    dependencies = {
        "postgresql": postgres_status,
        "ollama": ollama_status,
        "n8n": n8n_status,
    }

    if postgres_status.status != "up":
        overall = "not_ready"
    elif ollama_status.status != "up" or n8n_status.status == "unavailable":
        overall = "degraded"
    else:
        overall = "ready"

    return ReadinessResponse(
        status=overall,
        application=settings.APP_NAME,
        dependencies=dependencies,
    )
