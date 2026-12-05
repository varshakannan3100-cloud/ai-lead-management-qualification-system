"""FastAPI application factory, lifecycle management, and core system endpoints."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Annotated

from fastapi import Depends, FastAPI

from app.api import api_router
from app.core.config import Settings, get_settings
from app.db.session import dispose_engine
from app.schemas.system import HealthResponse, RootResponse

logger = logging.getLogger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and shutdown resources."""
    settings = get_settings()
    app.state.settings = settings
    logger.info(
        "Starting %s v%s (environment=%s, debug=%s)",
        settings.APP_NAME,
        settings.APP_VERSION,
        settings.ENVIRONMENT,
        settings.DEBUG,
    )
    yield
    dispose_engine()
    logger.info("Shutting down %s", settings.APP_NAME)


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    settings = get_settings()

    application = FastAPI(
        title=settings.APP_NAME,
        description=settings.APP_DESCRIPTION,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        lifespan=lifespan,
    )

    # Mount the central versioned API router for upcoming domain endpoints (Step 3+).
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
        summary="Service health check",
        tags=["System"],
    )
    async def health_check(
        current_settings: Annotated[Settings, Depends(get_settings)],
    ) -> HealthResponse:
        """Return service health status for readiness and liveness probes."""
        return HealthResponse(
            status="healthy",
            application=current_settings.APP_NAME,
        )

    return application


app = create_app()
