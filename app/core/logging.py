"""Centralized structured logging, log sanitization/redaction, and correlation context."""

from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import re
import sys
from typing import Any
from uuid import UUID, uuid4

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_URL_CREDENTIALS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(password|passwd|secret|webhook_secret|callback_secret|encryption_key|api_key|token|authorization|x-automation-secret)\b(\s*[:=]\s*)([^\s,;\"']+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "encryption_key",
    "authorization",
    "database_url",
    "dsn",
    "email",
    "requirements",
    "raw_body",
    "prompt",
    "llm_response",
    "cookie",
    "credential",
)

_CORRELATION_KEYS = (
    "http_method",
    "route_template",
    "status_code",
    "duration_ms",
    "lead_id",
    "analysis_id",
    "score_id",
    "automation_event_id",
    "external_execution_id",
    "attempt_number",
    "error_code",
)

_request_id_ctx: ContextVar[str | None] = ContextVar("a3_request_id", default=None)
_correlation_ctx: ContextVar[dict[str, Any] | None] = ContextVar("a3_correlation_fields", default=None)


def is_valid_request_id(value: str | None) -> bool:
    """Return True if an incoming X-Request-ID matches safe correlation constraints."""
    if not value or not isinstance(value, str):
        return False
    return bool(_REQUEST_ID_PATTERN.fullmatch(value))


def resolve_request_id(candidate: str | None) -> tuple[str, bool]:
    """Validate an incoming X-Request-ID or generate a safe UUIDv4 identifier."""
    if is_valid_request_id(candidate):
        assert candidate is not None
        return candidate, True
    return str(uuid4()), False


def get_request_id() -> str | None:
    """Return the active correlation request ID for the current execution context."""
    return _request_id_ctx.get()


def get_correlation_context() -> dict[str, Any]:
    """Return a shallow copy of active correlation fields for the current context."""
    current = _correlation_ctx.get()
    return dict(current) if current else {}


def start_request_context(
    request_id: str,
    *,
    http_method: str | None = None,
    route_template: str | None = None,
) -> tuple[Token[str | None], Token[dict[str, Any] | None]]:
    """Bind request correlation values to ContextVars and return reset tokens."""
    initial: dict[str, Any] = {}
    if http_method:
        initial["http_method"] = http_method
    if route_template:
        initial["route_template"] = route_template
    req_token = _request_id_ctx.set(request_id)
    corr_token = _correlation_ctx.set(initial)
    return req_token, corr_token


def reset_request_context(
    req_token: Token[str | None],
    corr_token: Token[dict[str, Any] | None],
) -> None:
    """Cleanly restore ContextVars after request handling finishes."""
    _correlation_ctx.reset(corr_token)
    _request_id_ctx.reset(req_token)


def clear_correlation_context() -> None:
    """Reset correlation ContextVars (useful after non-HTTP background/unit calls)."""
    _correlation_ctx.set(None)
    _request_id_ctx.set(None)


def bind_correlation_context(**fields: Any) -> None:
    """Attach safe correlation fields (e.g. lead_id, score_id) to the current context."""
    current = get_correlation_context()
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, UUID):
            current[key] = str(value)
        else:
            current[key] = value
    _correlation_ctx.set(current)


def sanitize_log_text(value: str, *, max_len: int = 500) -> str:
    """Strip control/newline characters and redact secrets, DSNs, and emails."""
    cleaned = _ANSI_ESCAPE_RE.sub("", value)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned).strip()
    cleaned = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


_NON_SENSITIVE_KEYS = frozenset({"prompt_version", "scoring_version"})


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _NON_SENSITIVE_KEYS:
        return False
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def redact_sensitive_data(value: Any, *, key_hint: str | None = None) -> Any:
    """Recursively redact sensitive keys, credentials, emails, and control chars."""
    if key_hint and _is_sensitive_key(key_hint):
        return "[REDACTED]"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        return {
            sanitize_log_text(str(k), max_len=80): redact_sensitive_data(v, key_hint=str(k))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_sensitive_data(item, key_hint=key_hint) for item in value]
    return value


class CorrelationFilter(logging.Filter):
    """Inject correlation fields and sanitized messages into every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.utc_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record.request_id = getattr(record, "request_id", None) or get_request_id()
        record.event = sanitize_log_text(str(getattr(record, "event", None) or record.name), max_len=100)

        active_corr = get_correlation_context()
        for key in _CORRELATION_KEYS:
            val = getattr(record, key, None)
            if val is None:
                val = active_corr.get(key)
            if isinstance(val, UUID):
                val = str(val)
            elif isinstance(val, str):
                val = sanitize_log_text(val, max_len=160)
            setattr(record, key, val)

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            setattr(record, "extra_fields", redact_sensitive_data(extra_fields))
        else:
            setattr(record, "extra_fields", None)
        return True


class JsonLogFormatter(logging.Formatter):
    """Emit structured single-line JSON logs suitable for production ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": getattr(record, "utc_timestamp", None),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", record.name),
            "message": sanitize_log_text(record.getMessage(), max_len=600),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id

        for key in _CORRELATION_KEYS:
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict) and extra_fields:
            for k, v in extra_fields.items():
                if k not in payload and v is not None:
                    payload[k] = v

        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__

        return json.dumps(payload, default=str, ensure_ascii=True)


class ConsoleLogFormatter(logging.Formatter):
    """Emit readable, single-line structured logs for local development."""

    def format(self, record: logging.LogRecord) -> str:
        ts = getattr(record, "utc_timestamp", "")
        level = record.levelname
        logger_name = record.name
        event = getattr(record, "event", logger_name)
        msg = sanitize_log_text(record.getMessage(), max_len=600)

        parts: list[str] = []
        request_id = getattr(record, "request_id", None)
        if request_id:
            parts.append(f"request_id={request_id}")

        for key in _CORRELATION_KEYS:
            val = getattr(record, key, None)
            if val is not None:
                parts.append(f"{key}={val}")

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            for k, v in extra_fields.items():
                if v is not None:
                    parts.append(f"{k}={v}")

        if record.exc_info and record.exc_info[0] is not None:
            parts.append(f"exception_type={record.exc_info[0].__name__}")

        suffix = f" | {' '.join(parts)}" if parts else ""
        return f"{ts} [{level}] {logger_name} ({event}): {msg}{suffix}"


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str,
    *,
    error_code: str | None = None,
    extra_fields: dict[str, Any] | None = None,
    **correlation_overrides: Any,
) -> None:
    """Log a structured application event with correlation and redaction."""
    extra: dict[str, Any] = {"event": event}
    if error_code:
        extra["error_code"] = error_code
    for key, val in correlation_overrides.items():
        if key in _CORRELATION_KEYS and val is not None:
            extra[key] = str(val) if isinstance(val, UUID) else val
    if extra_fields:
        extra["extra_fields"] = extra_fields
    logger.log(level, message, extra=extra)


def configure_logging(*, log_level: str = "INFO", log_format: str = "console") -> None:
    """Configure application logging cleanly without duplicating handlers."""
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    formatter: logging.Formatter = (
        JsonLogFormatter() if log_format.lower() == "json" else ConsoleLogFormatter()
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(numeric_level)
    handler.setFormatter(formatter)
    handler.addFilter(CorrelationFilter())

    app_logger = logging.getLogger("app")
    app_logger.handlers.clear()
    app_logger.addHandler(handler)
    app_logger.setLevel(numeric_level)
    app_logger.disabled = False
    app_logger.propagate = False
    for name, candidate in logging.Logger.manager.loggerDict.items():
        if isinstance(candidate, logging.Logger) and (name == "app" or name.startswith("app.")):
            candidate.disabled = False
