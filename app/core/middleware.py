"""Pure ASGI request correlation and structured HTTP access-logging middleware."""

import logging
import time

from fastapi import status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.exceptions import build_error_payload
from app.core.logging import (
    bind_correlation_context,
    get_correlation_context,
    log_event,
    reset_request_context,
    resolve_request_id,
    sanitize_log_text,
    start_request_context,
)

logger = logging.getLogger("app.http")
_exc_logger = logging.getLogger("app.exceptions")


def _extract_header(scope: Scope, header_name: bytes) -> str | None:
    """Read the first matching HTTP header value decoded safely as UTF-8."""
    target = header_name.lower()
    for name, value in scope.get("headers", ()):
        if name.lower() == target:
            return value.decode("latin-1", errors="ignore").strip()
    return None


def _upsert_response_header(headers: list[tuple[bytes, bytes]], name: bytes, value: bytes) -> list[tuple[bytes, bytes]]:
    lowered = name.lower()
    filtered = [(k, v) for k, v in headers if k.lower() != lowered]
    filtered.append((name, value))
    return filtered


class RequestCorrelationMiddleware:
    """Assign/validate X-Request-ID, isolate ContextVars, measure duration, and log HTTP traffic."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming_req_id = _extract_header(scope, b"x-request-id")
        request_id, accepted_incoming = resolve_request_id(incoming_req_id)
        method = str(scope.get("method", "GET")).upper()
        raw_path = str(scope.get("path", "/"))

        req_token, corr_token = start_request_context(
            request_id,
            http_method=method,
            route_template=None,
        )
        start_time = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                headers = list(message.get("headers", []))
                headers = _upsert_response_header(
                    headers, b"x-request-id", request_id.encode("ascii")
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
            bind_correlation_context(error_code="INTERNAL_SERVER_ERROR")
            log_event(
                _exc_logger,
                logging.ERROR,
                "api.unexpected_error",
                f"Unhandled unexpected exception ({type(exc).__name__}).",
                error_code="INTERNAL_SERVER_ERROR",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
            msg = "An unexpected internal error occurred. Please try again later."
            resp = JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=build_error_payload(
                    code="INTERNAL_SERVER_ERROR",
                    message=msg,
                    request_id=request_id,
                ),
                headers={"X-Request-ID": request_id},
            )
            await resp(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            route = scope.get("route")
            matched_path = getattr(route, "path", None)
            if isinstance(matched_path, str):
                if raw_path.startswith("/api/v1/") and not matched_path.startswith("/api/v1"):
                    route_template = f"/api/v1{matched_path}"
                else:
                    route_template = matched_path
            else:
                route_template = sanitize_log_text(raw_path, max_len=160)
            corr = get_correlation_context()

            log_level = (
                logging.ERROR
                if status_code >= 500
                else logging.WARNING
                if status_code >= 400
                else logging.INFO
            )
            extra_fields = {"request_id_replaced": True} if (incoming_req_id and not accepted_incoming) else None
            log_event(
                logger,
                log_level,
                "http.request.completed",
                f"{method} {route_template} -> {status_code} ({duration_ms}ms)",
                http_method=method,
                route_template=route_template,
                status_code=status_code,
                duration_ms=duration_ms,
                lead_id=corr.get("lead_id"),
                analysis_id=corr.get("analysis_id"),
                score_id=corr.get("score_id"),
                automation_event_id=corr.get("automation_event_id"),
                external_execution_id=corr.get("external_execution_id"),
                attempt_number=corr.get("attempt_number"),
                error_code=corr.get("error_code"),
                extra_fields=extra_fields,
            )
            reset_request_context(req_token, corr_token)
