"""Standardized API error response schemas for OpenAPI documentation and handlers."""

from typing import Any

from pydantic import BaseModel, Field


class ValidationErrorItem(BaseModel):
    """Sanitized validation failure item (excludes raw user inputs)."""

    loc: list[str | int] = Field(description="Path to the invalid request field or parameter.")
    msg: str = Field(description="Human-readable validation message.")
    type: str = Field(description="Machine-readable Pydantic validation error type.")


class ErrorDetail(BaseModel):
    """Structured machine- and human-readable error envelope."""

    code: str = Field(
        description="Stable machine-readable application error code (e.g., LEAD_NOT_FOUND)."
    )
    message: str = Field(description="Safe human-readable error description.")
    request_id: str | None = Field(
        default=None,
        description="Correlation request identifier matching the X-Request-ID header.",
    )
    details: list[ValidationErrorItem] | dict[str, Any] | None = Field(
        default=None,
        description="Optional sanitized validation or context details.",
    )


class ErrorResponse(BaseModel):
    """Standardized API error payload preserving backward-compatible `detail`."""

    error: ErrorDetail = Field(description="Structured error metadata and correlation ID.")
    detail: str | list[ValidationErrorItem] = Field(
        description="Backward-compatible summary string or sanitized validation error list."
    )
