"""FastAPI application factory, lifecycle management, and core system endpoints."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Response, status

from app.api import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, log_event
from app.core.middleware import RequestCorrelationMiddleware
from app.db.session import dispose_engine
from app.schemas.error import ErrorResponse
from app.schemas.system import HealthResponse, ReadinessResponse, RootResponse
from app.services.readiness_service import evaluate_readiness

logger = logging.getLogger("app.main")

_STANDARD_ERROR_RESPONSES = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Authentication failed"},
    404: {"model": ErrorResponse, "description": "Requested resource not found"},
    409: {"model": ErrorResponse, "description": "Business rule or state conflict"},
    422: {"model": ErrorResponse, "description": "Request validation failed"},
    500: {"model": ErrorResponse, "description": "Sanitized internal server error"},
    502: {"model": ErrorResponse, "description": "Upstream dependency returned invalid response"},
    503: {"model": ErrorResponse, "description": "Required dependency unavailable"},
    504: {"model": ErrorResponse, "description": "Upstream dependency timed out"},
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and shutdown resources."""
    settings = get_settings()
    configure_logging(log_level=settings.LOG_LEVEL, log_format=settings.LOG_FORMAT)
    app.state.settings = settings
    log_event(
        logger,
        logging.INFO,
        "app.startup",
        f"Starting {settings.APP_NAME} v{settings.APP_VERSION}",
        extra_fields={"environment": settings.ENVIRONMENT, "debug": settings.DEBUG},
    )
    yield
    dispose_engine()
    log_event(logger, logging.INFO, "app.shutdown", f"Shutting down {settings.APP_NAME}")


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    settings = get_settings()
    configure_logging(log_level=settings.LOG_LEVEL, log_format=settings.LOG_FORMAT)

    application = FastAPI(
        title=settings.APP_NAME,
        description=settings.APP_DESCRIPTION,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        lifespan=lifespan,
        responses=_STANDARD_ERROR_RESPONSES,
    )

    register_exception_handlers(application)
    application.add_middleware(RequestCorrelationMiddleware)

    # Mount the central versioned API router.
    application.include_router(api_router, prefix=settings.API_V1_PREFIX)

    @application.get(
        "/",
        response_model=RootResponse,
        summary="Service root information",
        tags=["System"],
    )
    async def read_root(
        current_settings: Annotated[Settings, Depends(get_settings)],
    ) -> RootResponse:
        """Return basic service metadata and running status."""
        return RootResponse(
            message=f"Welcome to {current_settings.APP_NAME}",
            version=current_settings.APP_VERSION,
            status="running",
        )

    @application.get(
        "/health",
        response_model=HealthResponse,
        summary="Service liveness health check",
        tags=["System"],
    )
    async def health_check(
        current_settings: Annotated[Settings, Depends(get_settings)],
    ) -> HealthResponse:
        """Lightweight application liveness probe (does not invoke external dependencies)."""
        return HealthResponse(
            status="healthy",
            application=current_settings.APP_NAME,
        )

    @application.get(
        "/ready",
        response_model=ReadinessResponse,
        responses={
            200: {"model": ReadinessResponse, "description": "PostgreSQL ready (or degraded optional dependencies)"},
            503: {"model": ReadinessResponse, "description": "Essential PostgreSQL dependency unavailable"},
        },
        summary="Dependency readiness check",
        description=(
            "Check PostgreSQL (essential), Ollama API (optional/degraded without loading the model), "
            "and n8n health (optional/degraded) within bounded timeouts. Returns 503 if PostgreSQL is down."
        ),
        tags=["System"],
    )
    def readiness_check(
        response: Response,
        current_settings: Annotated[Settings, Depends(get_settings)],
    ) -> ReadinessResponse:
        """Verify essential and optional dependency readiness cleanly."""
        result = evaluate_readiness(current_settings)
        if result.status == "not_ready":
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return result

    return application


app = create_app()
