"""Lightweight synchronous HTTP client for local Ollama inference."""

import json
import logging
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    OllamaError,
    OllamaInvalidResponseError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)
from app.core.logging import get_request_id, log_event

logger = logging.getLogger("app.services.ollama_client")

T = TypeVar("T", bound=BaseModel)

__all__ = [
    "OllamaClient",
    "OllamaError",
    "OllamaInvalidResponseError",
    "OllamaModelNotFoundError",
    "OllamaTimeoutError",
    "OllamaUnavailableError",
    "get_ollama_client",
]


class OllamaClient:
    """Synchronous HTTP client wrapping Ollama's `/api/tags` and `/api/chat` endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float = 60.0,
        temperature: float = 0.1,
        max_output_tokens: int = 512,
        num_ctx: int = 2048,
        max_parse_retries: int = 1,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.num_ctx = num_ctx
        self.max_parse_retries = max(0, max_parse_retries)

    @classmethod
    def from_settings(cls, settings: Settings) -> "OllamaClient":
        """Construct an OllamaClient from validated application Settings."""
        return cls(
            base_url=settings.OLLAMA_BASE_URL,
            model=settings.OLLAMA_MODEL,
            timeout_seconds=settings.OLLAMA_TIMEOUT_SECONDS,
            temperature=settings.OLLAMA_TEMPERATURE,
            max_output_tokens=settings.OLLAMA_MAX_OUTPUT_TOKENS,
            num_ctx=settings.OLLAMA_NUM_CTX,
        )

    def _new_http_client(self) -> httpx.Client:
        """Create a bounded HTTPX client with explicit timeouts and correlation header."""
        req_id = get_request_id()
        headers = {"X-Request-ID": req_id} if req_id else {}
        return httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(self.timeout_seconds, connect=5.0),
        )

    def check_availability(self) -> bool:
        """Return True if the local Ollama HTTP API is reachable."""
        try:
            with self._new_http_client() as client:
                response = client.get("/api/tags")
                return response.status_code == 200
        except httpx.HTTPError:
            return False

    def is_model_available(self, model_name: str | None = None) -> bool:
        """Check whether the configured model is listed by Ollama `/api/tags`."""
        target = model_name or self.model
        try:
            with self._new_http_client() as client:
                response = client.get("/api/tags")
                response.raise_for_status()
                payload = response.json()
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError("Timed out checking available Ollama models.") from exc
        except httpx.ConnectError as exc:
            raise OllamaUnavailableError("Ollama server is unavailable.") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaInvalidResponseError(
                "Received invalid response while checking Ollama models."
            ) from exc

        models = payload.get("models", [])
        if not isinstance(models, list):
            return False

        available_names = {
            item.get("name") for item in models if isinstance(item, dict) and item.get("name")
        }
        return target in available_names or (
            ":" not in target and f"{target}:latest" in available_names
        )

    def generate_structured_analysis(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        """Invoke `/api/chat` with structured JSON schema output and validate via Pydantic."""
        request_payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "format": response_model.model_json_schema(),
            "options": {
                "temperature": self.temperature,
                "num_predict": self.max_output_tokens,
                "num_ctx": self.num_ctx,
            },
        }

        attempts = 1 + self.max_parse_retries
        last_parse_error: Exception | None = None

        with self._new_http_client() as client:
            for attempt in range(1, attempts + 1):
                try:
                    response = client.post("/api/chat", json=request_payload)
                except httpx.TimeoutException as exc:
                    raise OllamaTimeoutError(
                        "AI qualification timed out while waiting for the local LLM."
                    ) from exc
                except httpx.ConnectError as exc:
                    raise OllamaUnavailableError(
                        "Local Ollama server is unavailable."
                    ) from exc
                except httpx.HTTPError as exc:
                    raise OllamaUnavailableError(
                        "Failed to communicate with the local Ollama server."
                    ) from exc

                if response.status_code == 404:
                    raise OllamaModelNotFoundError(
                        f"Configured Ollama model '{self.model}' is not installed."
                    )
                if response.status_code >= 400:
                    raise OllamaInvalidResponseError(
                        f"Ollama returned unexpected HTTP status {response.status_code}."
                    )

                try:
                    raw_body = response.json()
                    content = raw_body["message"]["content"]
                    if not isinstance(content, str):
                        raise TypeError("message.content must be a JSON string.")
                    parsed_json = json.loads(content)
                    return response_model.model_validate(parsed_json)
                except (ValueError, KeyError, TypeError, ValidationError) as exc:
                    last_parse_error = exc
                    log_event(
                        logger,
                        logging.WARNING,
                        "ollama.inference.retry",
                        f"Ollama structured output validation failed ({type(exc).__name__}).",
                        attempt_number=attempt,
                        extra_fields={"max_attempts": attempts, "model": self.model},
                    )

        raise OllamaInvalidResponseError(
            "Local LLM returned malformed or invalid structured output."
        ) from last_parse_error


def get_ollama_client() -> OllamaClient:
    """FastAPI dependency returning an OllamaClient configured from Settings."""
    return OllamaClient.from_settings(get_settings())
