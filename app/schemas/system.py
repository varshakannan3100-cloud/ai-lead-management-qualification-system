"""System and infrastructure response schemas."""

from pydantic import BaseModel, Field


class RootResponse(BaseModel):
    """Response payload returned by the root endpoint (`GET /`)."""

    message: str = Field(description="Welcome message with the application name.")
    version: str = Field(description="Current API version.")
    status: str = Field(description="Current operational state of the service.")


class HealthResponse(BaseModel):
    """Response payload returned by the health check endpoint (`GET /health`)."""

    status: str = Field(description="Health probe status.")
    application: str = Field(description="Configured application name.")
