"""Authenticated synchronous HTTP client for dispatching events to n8n webhooks."""

from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import time
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import N8nConfigurationError
from app.core.logging import get_request_id

logger = logging.getLogger("app.services.n8n_client")

__all__ = [
    "N8nConfigurationError",
    "N8nDispatchResult",
    "N8nWebhookClient",
    "get_n8n_client",
    "sign_webhook_payload",
]


@dataclass(frozen=True)
class N8nDispatchResult:
    """Structured outcome of a single outbound webhook dispatch attempt."""

    accepted: bool
    status_code: int | None = None
    external_execution_id: str | None = None
    retryable: bool = False
    error_code: str | None = None
    error_message: str | None = None


def sign_webhook_payload(secret: str, timestamp: str, body_bytes: bytes) -> str:
    """Compute an HMAC-SHA256 signature over `{timestamp}.{raw_body}`."""
    signed_content = f"{timestamp}.".encode("utf-8") + body_bytes
    digest = hmac.new(secret.encode("utf-8"), signed_content, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class N8nWebhookClient:
    """Lightweight HTTPX client for authenticated outbound n8n webhook delivery."""

    def __init__(
        self,
        *,
        webhook_url: str | None,
        webhook_secret: str | None,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 15.0,
    ) -> None:
        self.webhook_url = webhook_url.rstrip("/") if webhook_url else None
        self.webhook_secret = webhook_secret
        self.connect_timeout_seconds = connect_timeout_seconds
        self.read_timeout_seconds = read_timeout_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> "N8nWebhookClient":
        """Build an N8nWebhookClient from validated application Settings."""
        return cls(
            webhook_url=settings.N8N_WEBHOOK_URL,
            webhook_secret=settings.N8N_WEBHOOK_SECRET,
            connect_timeout_seconds=settings.N8N_CONNECT_TIMEOUT_SECONDS,
            read_timeout_seconds=settings.N8N_READ_TIMEOUT_SECONDS,
        )

    def _new_http_client(self) -> httpx.Client:
        """Create a bounded HTTPX client with explicit connect and read timeouts."""
        timeout = httpx.Timeout(
            timeout=self.read_timeout_seconds,
            connect=self.connect_timeout_seconds,
        )
        return httpx.Client(timeout=timeout)

    def dispatch_event(
        self,
        *,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> N8nDispatchResult:
        """Send an authenticated webhook POST to n8n and classify the response."""
        if not self.webhook_url:
            raise N8nConfigurationError("N8N_WEBHOOK_URL is not configured.")
        if not self.webhook_secret:
            raise N8nConfigurationError("N8N_WEBHOOK_SECRET is not configured.")

        body_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = sign_webhook_payload(self.webhook_secret, timestamp, body_bytes)

        headers = {
            "Content-Type": "application/json",
            "X-Automation-Secret": self.webhook_secret,
            "X-Automation-Timestamp": timestamp,
            "X-Automation-Signature": signature,
            "X-Idempotency-Key": idempotency_key,
        }
        req_id = get_request_id()
        if req_id:
            headers["X-Request-ID"] = req_id

        try:
            with self._new_http_client() as client:
                response = client.post(self.webhook_url, content=body_bytes, headers=headers)
        except httpx.ConnectError:
            return N8nDispatchResult(
                accepted=False,
                retryable=True,
                error_code="N8N_CONNECTION_ERROR",
                error_message="Unable to connect to n8n webhook endpoint.",
            )
        except httpx.TimeoutException:
            # Ambiguous outcome: n8n may have received the webhook before the read timed out.
            return N8nDispatchResult(
                accepted=False,
                retryable=True,
                error_code="N8N_TIMEOUT_AMBIGUOUS",
                error_message="Timed out waiting for n8n webhook acknowledgement.",
            )
        except httpx.HTTPError as exc:
            logger.warning("n8n HTTP transport failure (%s).", type(exc).__name__)
            return N8nDispatchResult(
                accepted=False,
                retryable=True,
                error_code="N8N_HTTP_TRANSPORT_ERROR",
                error_message="HTTP transport failure while contacting n8n.",
            )

        code = response.status_code
        if 200 <= code < 300:
            execution_id: str | None = None
            try:
                parsed = response.json()
                if isinstance(parsed, dict):
                    raw_id = parsed.get("execution_id") or parsed.get("external_execution_id")
                    if isinstance(raw_id, str) and raw_id.strip():
                        execution_id = raw_id.strip()[:128]
            except ValueError:
                pass
            return N8nDispatchResult(
                accepted=True,
                status_code=code,
                external_execution_id=execution_id,
            )

        if code in (401, 403):
            return N8nDispatchResult(
                accepted=False,
                status_code=code,
                retryable=False,
                error_code="N8N_AUTH_ERROR",
                error_message=f"n8n rejected webhook authentication (HTTP {code}).",
            )

        if code in (400, 404, 422):
            return N8nDispatchResult(
                accepted=False,
                status_code=code,
                retryable=False,
                error_code="N8N_PERMANENT_CLIENT_ERROR",
                error_message=f"n8n rejected webhook payload or route (HTTP {code}).",
            )

        return N8nDispatchResult(
            accepted=False,
            status_code=code,
            retryable=True,
            error_code="N8N_TRANSIENT_SERVER_ERROR",
            error_message=f"n8n returned transient status HTTP {code}.",
        )


def get_n8n_client() -> N8nWebhookClient:
    """FastAPI dependency returning an N8nWebhookClient configured from Settings."""
    return N8nWebhookClient.from_settings(get_settings())
