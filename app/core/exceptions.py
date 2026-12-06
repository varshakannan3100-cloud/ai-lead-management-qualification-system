"""Centralized domain exceptions and FastAPI exception handlers."""

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import (
    bind_correlation_context,
    get_request_id,
    log_event,
    sanitize_log_text,
)

logger = logging.getLogger("app.exceptions")

_HTTP_STATUS_ERROR_CODES: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "RESOURCE_NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    422: "VALIDATION_ERROR",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "INTERNAL_SERVER_ERROR",
    status.HTTP_502_BAD_GATEWAY: "BAD_GATEWAY",
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
    status.HTTP_504_GATEWAY_TIMEOUT: "GATEWAY_TIMEOUT",
}


class AppError(Exception):
    """Base application exception carrying safe client status, code, and message."""

    default_status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code: str = "INTERNAL_SERVER_ERROR"
    default_message: str = "An unexpected internal error occurred. Please try again later."
    default_log_level: int = logging.ERROR

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
        log_level: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.code = code or self.default_code
        self.status_code = status_code or self.default_status_code
        self.details = details
        self.log_level = log_level if log_level is not None else self.default_log_level
        self.headers = headers
        super().__init__(self.message)


class ResourceNotFoundError(AppError):
    """Raised when a requested domain entity does not exist."""

    default_status_code = status.HTTP_404_NOT_FOUND
    default_code = "RESOURCE_NOT_FOUND"
    default_message = "Requested resource was not found."
    default_log_level = logging.WARNING


class InvalidBusinessOperationError(AppError):
    """Raised when an operation violates business prerequisites or state rules."""

    default_status_code = status.HTTP_409_CONFLICT
    default_code = "INVALID_BUSINESS_OPERATION"
    default_message = "The requested operation cannot be performed in the current state."
    default_log_level = logging.WARNING


class AuthenticationError(AppError):
    """Raised when internal webhook or callback authentication fails."""

    default_status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "AUTHENTICATION_FAILED"
    default_message = "Invalid authentication credentials."
    default_log_level = logging.WARNING


class DatabaseError(AppError):
    """Base exception for safe PostgreSQL failure handling."""

    default_status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code = "DATABASE_ERROR"
    default_message = "Database operation failed. Please try again later."
    default_log_level = logging.ERROR


class DatabaseConnectivityError(DatabaseError):
    """Raised when PostgreSQL cannot be reached or is unavailable."""

    default_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "DATABASE_UNAVAILABLE"
    default_message = "Database service is temporarily unavailable."


class DatabaseTransactionError(DatabaseError):
    """Raised when a database query or transaction fails."""

    default_status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code = "DATABASE_ERROR"
    default_message = "Database operation failed. Please try again later."


class ExternalDependencyError(AppError):
    """Base exception for upstream local service failures (Ollama / n8n)."""

    default_status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "EXTERNAL_DEPENDENCY_ERROR"
    default_message = "An external dependency failed while processing the request."
    default_log_level = logging.ERROR


class OllamaError(ExternalDependencyError):
    """Base exception for Ollama client failures."""

    default_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "OLLAMA_ERROR"
    default_message = "Local Ollama inference service error."


class OllamaUnavailableError(OllamaError):
    """Raised when the Ollama HTTP server cannot be reached."""

    default_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "OLLAMA_UNAVAILABLE"
    default_message = "Local Ollama server is unavailable."


class OllamaModelNotFoundError(OllamaError):
    """Raised when the configured model is not available in Ollama."""

    default_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "OLLAMA_MODEL_NOT_FOUND"
    default_message = "Configured Ollama model is not installed."


class OllamaTimeoutError(OllamaError):
    """Raised when Ollama inference exceeds the configured timeout."""

    default_status_code = status.HTTP_504_GATEWAY_TIMEOUT
    default_code = "OLLAMA_TIMEOUT"
    default_message = "AI qualification timed out while waiting for the local LLM."


class OllamaInvalidResponseError(OllamaError):
    """Raised when Ollama returns malformed JSON or invalid structured output."""

    default_status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "OLLAMA_INVALID_RESPONSE"
    default_message = "Local LLM returned malformed or invalid structured output."


class QualificationError(InvalidBusinessOperationError):
    """Raised when AI lead qualification cannot complete."""

    default_code = "QUALIFICATION_FAILED"


class ScoringError(InvalidBusinessOperationError):
    """Base exception for lead scoring prerequisites and failures."""

    default_code = "SCORING_PREREQUISITE_ERROR"


class ScoringPrerequisiteError(ScoringError):
    """Base prerequisite error raised when a lead lacks a valid AI analysis for scoring."""


class MissingAnalysisError(ScoringPrerequisiteError):
    """Raised when no AI analysis exists yet for the lead."""

    default_code = "MISSING_AI_ANALYSIS"


class StaleAnalysisError(ScoringPrerequisiteError):
    """Raised when the latest AI analysis is outdated relative to current lead data."""

    default_code = "STALE_AI_ANALYSIS"


class UnsupportedAnalysisVersionError(ScoringPrerequisiteError):
    """Raised when the latest AI analysis uses an unsupported historical prompt version."""

    default_code = "UNSUPPORTED_ANALYSIS_VERSION"


class AutomationAuthorizationError(AuthenticationError):
    """Raised when automation callback/webhook authorization fails."""

    default_code = "AUTOMATION_UNAUTHORIZED"


class AutomationPrerequisiteError(InvalidBusinessOperationError):
    """Raised when a lead is ineligible or lacks prerequisites for automation."""

    default_code = "AUTOMATION_PREREQUISITE_ERROR"


class AutomationStateError(InvalidBusinessOperationError):
    """Raised when an automation state transition is invalid."""

    default_code = "INVALID_AUTOMATION_STATE"


class N8nConfigurationError(ExternalDependencyError):
    """Raised when n8n webhook URL or authentication secret is not configured."""

    default_status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "N8N_NOT_CONFIGURED"
    default_message = "n8n webhook integration is not configured."


class N8nConnectionError(ExternalDependencyError):
    """Raised when n8n webhook connectivity fails outside retryable outbox handling."""

    default_status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "N8N_CONNECTION_ERROR"
    default_message = "Unable to connect to n8n webhook endpoint."


class N8nExecutionError(ExternalDependencyError):
    """Raised when n8n execution fails permanently."""

    default_status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "N8N_EXECUTION_ERROR"
    default_message = "n8n workflow execution failed."


def build_error_payload(
    *,
    code: str,
    message: str,
    detail: Any = None,
    details: Any = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Construct the standardized error JSON body with backward-compatible `detail`."""
    req_id = request_id if request_id is not None else get_request_id()
    error_obj: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": req_id,
    }
    if details is not None:
        error_obj["details"] = details

    return {
        "error": error_obj,
        "detail": detail if detail is not None else message,
    }


def sanitize_validation_errors(errors: list[dict[str, Any]] | tuple[Any, ...]) -> list[dict[str, Any]]:
    """Strip raw user input values and internal context from Pydantic validation errors."""
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        loc = [part for part in err.get("loc", ()) if isinstance(part, (str, int))]
        msg = sanitize_log_text(str(err.get("msg", "Invalid value.")), max_len=240)
        err_type = sanitize_log_text(str(err.get("type", "value_error")), max_len=80)
        sanitized.append({"loc": loc, "msg": msg, "type": err_type})
    return sanitized


def _response_headers(extra_headers: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(extra_headers or {})
    req_id = get_request_id()
    if req_id:
        headers["X-Request-ID"] = req_id
    return headers


def _http_exception_code(exc: StarletteHTTPException) -> str:
    if exc.headers and "X-Error-Code" in exc.headers:
        return exc.headers["X-Error-Code"]
    return _HTTP_STATUS_ERROR_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized exception handlers on the FastAPI application."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        bind_correlation_context(error_code=exc.code)
        log_event(
            logger,
            exc.log_level,
            "api.app_error",
            exc.message,
            error_code=exc.code,
            status_code=exc.status_code,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=exc.code,
                message=exc.message,
                details=exc.details,
            ),
            headers=_response_headers(exc.headers),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_errors = sanitize_validation_errors(exc.errors())
        bind_correlation_context(error_code="VALIDATION_ERROR")
        log_event(
            logger,
            logging.WARNING,
            "api.validation_error",
            f"Request validation failed with {len(safe_errors)} error(s).",
            error_code="VALIDATION_ERROR",
            status_code=422,
        )
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                code="VALIDATION_ERROR",
                message="Request validation failed.",
                detail=safe_errors,
                details=safe_errors,
            ),
            headers=_response_headers(),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _http_exception_code(exc)
        message = (
            sanitize_log_text(exc.detail, max_len=300)
            if isinstance(exc.detail, str)
            else "HTTP request failed."
        )
        bind_correlation_context(error_code=code)
        log_level = logging.ERROR if exc.status_code >= 500 else logging.WARNING
        log_event(
            logger,
            log_level,
            "api.http_error",
            message,
            error_code=code,
            status_code=exc.status_code,
        )
        headers = dict(exc.headers or {})
        headers.pop("X-Error-Code", None)
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=code,
                message=message,
                detail=exc.detail if isinstance(exc.detail, (str, list)) else message,
            ),
            headers=_response_headers(headers),
        )

    @app.exception_handler(SQLAlchemyError)
    async def handle_sqlalchemy_error(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
        bind_correlation_context(error_code="DATABASE_ERROR")
        log_event(
            logger,
            logging.ERROR,
            "api.database_error",
            f"Unhandled SQLAlchemy failure ({type(exc).__name__}).",
            error_code="DATABASE_ERROR",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
        msg = "Database operation failed. Please try again later."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(code="DATABASE_ERROR", message=msg),
            headers=_response_headers(),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        bind_correlation_context(error_code="INTERNAL_SERVER_ERROR")
        log_event(
            logger,
            logging.ERROR,
            "api.unexpected_error",
            f"Unhandled unexpected exception ({type(exc).__name__}).",
            error_code="INTERNAL_SERVER_ERROR",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
        msg = "An unexpected internal error occurred. Please try again later."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(code="INTERNAL_SERVER_ERROR", message=msg),
            headers=_response_headers(),
        )
