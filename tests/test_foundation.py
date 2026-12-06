"""Foundation tests for configuration and FastAPI core endpoints."""

import json
import os
import unittest
from unittest.mock import patch

import anyio

from app.core.config import Settings, get_settings
from app.main import app


async def _asgi_request(method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    """Send an ASGI HTTP request directly to the FastAPI app without external HTTP clients."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_messages: list[dict] = []
    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent_messages.append(message)

    await app(scope, receive, send)

    start_msg = next(msg for msg in sent_messages if msg["type"] == "http.response.start")
    body = b"".join(
        msg.get("body", b"") for msg in sent_messages if msg["type"] == "http.response.body"
    )
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start_msg["headers"]}
    return start_msg["status"], headers, body


class TestSettings(unittest.TestCase):
    """Verify Pydantic Settings loading and validation."""

    def tearDown(self) -> None:
        get_settings.cache_clear()

    def test_default_settings(self) -> None:
        settings = Settings(_env_file=None)
        self.assertEqual(settings.APP_NAME, "AI Lead Management System")
        self.assertEqual(settings.APP_VERSION, "1.0.0")
        self.assertEqual(settings.ENVIRONMENT, "development")
        self.assertFalse(settings.DEBUG)
        self.assertIsNone(settings.DATABASE_URL)

    def test_environment_variable_overrides(self) -> None:
        env_vars = {
            "ENVIRONMENT": "production",
            "DEBUG": "true",
            "DATABASE_URL": "postgresql+psycopg://user:pass@localhost:5432/testdb",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            get_settings.cache_clear()
            settings = get_settings()
            self.assertEqual(settings.ENVIRONMENT, "production")
            self.assertTrue(settings.DEBUG)
            self.assertEqual(
                settings.DATABASE_URL,
                "postgresql+psycopg://user:pass@localhost:5432/testdb",
            )

    def test_invalid_environment_raises_clear_error(self) -> None:
        with patch.dict(os.environ, {"ENVIRONMENT": "invalid_env"}, clear=False):
            get_settings.cache_clear()
            with self.assertRaises(RuntimeError) as ctx:
                get_settings()
            self.assertIn("Invalid application configuration", str(ctx.exception))
            self.assertIn("ENVIRONMENT", str(ctx.exception))

    def test_database_host_overrides_preserve_credentials(self) -> None:
        settings = Settings(
            _env_file=None,
            DATABASE_URL="postgresql+psycopg://lead_dev:pw_dev@127.0.0.1:5432/lead_management",
            TEST_DATABASE_URL="postgresql+psycopg://lead_test:pw_test@127.0.0.1:5432/lead_management_test",
            DB_HOST_OVERRIDE="a3-lead-postgres",
            TEST_DB_HOST_OVERRIDE="a3-lead-postgres",
        )
        self.assertEqual(
            settings.DATABASE_URL,
            "postgresql+psycopg://lead_dev:pw_dev@a3-lead-postgres:5432/lead_management",
        )
        self.assertEqual(
            settings.TEST_DATABASE_URL,
            "postgresql+psycopg://lead_test:pw_test@a3-lead-postgres:5432/lead_management_test",
        )
        self.assertNotIn("pw_dev", repr(settings))


class TestFoundationEndpoints(unittest.TestCase):
    """Verify FastAPI lifespan, core endpoints, and OpenAPI docs."""

    def test_lifespan_startup_and_shutdown(self) -> None:
        async def run_lifespan() -> None:
            async with app.router.lifespan_context(app):
                self.assertEqual(app.state.settings.APP_NAME, "AI Lead Management System")

        anyio.run(run_lifespan)

    def test_root_endpoint(self) -> None:
        status, _, body = anyio.run(_asgi_request, "GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {
                "message": "Welcome to AI Lead Management System",
                "version": "1.0.0",
                "status": "running",
            },
        )

    def test_health_endpoint(self) -> None:
        status, _, body = anyio.run(_asgi_request, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {
                "status": "healthy",
                "application": "AI Lead Management System",
            },
        )

    def test_documentation_endpoints(self) -> None:
        openapi_status, _, openapi_body = anyio.run(_asgi_request, "GET", "/openapi.json")
        self.assertEqual(openapi_status, 200)
        schema = json.loads(openapi_body)
        self.assertEqual(schema["info"]["title"], "AI Lead Management System")
        self.assertEqual(schema["info"]["version"], "1.0.0")
        self.assertIn("/", schema["paths"])
        self.assertIn("/health", schema["paths"])

        docs_status, docs_headers, _ = anyio.run(_asgi_request, "GET", "/docs")
        self.assertEqual(docs_status, 200)
        self.assertIn("text/html", docs_headers.get("content-type", ""))

        redoc_status, redoc_headers, _ = anyio.run(_asgi_request, "GET", "/redoc")
        self.assertEqual(redoc_status, 200)
        self.assertIn("text/html", redoc_headers.get("content-type", ""))


if __name__ == "__main__":
    unittest.main()
