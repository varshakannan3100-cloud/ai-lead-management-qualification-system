"""Tests for centralized exception handling, structured logging, correlation, and readiness."""

import io
import json
import logging
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import anyio
import httpx
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import (
    ConsoleLogFormatter,
    CorrelationFilter,
    JsonLogFormatter,
    get_request_id,
    redact_sensitive_data,
    resolve_request_id,
    sanitize_log_text,
)
from app.db.session import create_db_engine, get_db, get_session_factory
from app.main import app, create_app
from app.services.n8n_client import N8nWebhookClient
from app.services.ollama_client import OllamaClient, get_ollama_client


async def _asgi_request(
    target_app,
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict]:
    raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    req_headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
    if json_body is not None:
        req_headers.append((b"content-type", b"application/json"))
    for k, v in (headers or {}).items():
        req_headers.append((k.lower().encode("ascii"), v.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": req_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent: list[dict] = []
    sent_body = False

    async def receive() -> dict:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    await target_app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    resp_headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in start.get("headers", [])
    }
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], resp_headers, json.loads(body)


def _capture_app_logs(fmt: str = "json") -> tuple[io.StringIO, logging.Handler]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(JsonLogFormatter() if fmt == "json" else ConsoleLogFormatter())
    handler.addFilter(CorrelationFilter())
    app_logger = logging.getLogger("app")
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.DEBUG)
    return stream, handler


class TestLoggingRedactionAndCorrelation(unittest.TestCase):
    """Verify request ID validation, log redaction, and formatter structure."""

    def test_valid_and_invalid_request_ids(self) -> None:
        rid_ok, accepted = resolve_request_id("req_abc-123.xyz")
        self.assertTrue(accepted)
        self.assertEqual(rid_ok, "req_abc-123.xyz")

        for bad in [
            "bad\nid=spoofed",
            "has spaces",
            "bad;chars$()",
            "x" * 65,
            "",
            None,
        ]:
            with self.subTest(bad=bad):
                generated, was_accepted = resolve_request_id(bad)
                self.assertFalse(was_accepted)
                UUID(generated)

    def test_log_sanitization_strips_control_chars_and_redacts_secrets(self) -> None:
        raw = (
            "Error\r\nFAKE LOG LINE\tpostgresql+psycopg://lead_dev:SuperSecretPw99@127.0.0.1:5432/db "
            "email=alice@example.com secret=tok_12345 Bearer abc.def.ghi"
        )
        cleaned = sanitize_log_text(raw)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("SuperSecretPw99", cleaned)
        self.assertNotIn("alice@example.com", cleaned)
        self.assertNotIn("tok_12345", cleaned)
        self.assertNotIn("abc.def.ghi", cleaned)
        self.assertIn("[REDACTED]", cleaned)
        self.assertIn("[REDACTED_EMAIL]", cleaned)

        redacted = redact_sensitive_data(
            {
                "lead_id": "123",
                "email": "user@example.com",
                "requirements": "Secret customer note",
                "webhook_secret": "whsec_abc",
                "safe_count": 3,
            }
        )
        self.assertEqual(redacted["email"], "[REDACTED]")
        self.assertEqual(redacted["requirements"], "[REDACTED]")
        self.assertEqual(redacted["webhook_secret"], "[REDACTED]")
        self.assertEqual(redacted["safe_count"], 3)


class TestStep9ErrorHandlingAndReadiness(unittest.TestCase):
    """Integration tests on isolated test DB for exceptions, correlation, logging, and readiness."""

    @classmethod
    def setUpClass(cls) -> None:
        settings = get_settings()
        if not settings.TEST_DATABASE_URL or settings.TEST_DATABASE_URL == settings.DATABASE_URL:
            raise RuntimeError("Isolated TEST_DATABASE_URL is required.")
        alembic_cfg = Config("alembic.ini")
        alembic_cfg.set_main_option(
            "sqlalchemy.url", settings.TEST_DATABASE_URL.replace("%", "%%")
        )
        command.upgrade(alembic_cfg, "head")
        cls.test_engine = create_db_engine(settings.TEST_DATABASE_URL)
        cls.TestSessionLocal = sessionmaker(
            bind=cls.test_engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.test_engine.dispose()

    def setUp(self) -> None:
        def override_get_db():
            db = self.TestSessionLocal()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_session_factory] = lambda: self.TestSessionLocal
        with self.TestSessionLocal() as db:
            db.execute(text("TRUNCATE TABLE automation_events, lead_scores, lead_analyses, leads CASCADE"))
            db.commit()

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def _create_lead(self) -> str:
        status_code, _, data = anyio.run(
            lambda: _asgi_request(
                app,
                "POST",
                "/api/v1/leads",
                json_body={
                    "name": "Step9 Tester",
                    "email": "step9.tester@example.com",
                    "company": "Observability Corp",
                    "requirements": "Verify structured logging and error handling.",
                    "budget": "$12,000",
                    "timeline": "30 days",
                },
            )
        )
        self.assertEqual(status_code, 201)
        return data["id"]

    def test_request_id_generation_replacement_and_concurrency_isolation(self) -> None:
        # 1. Generated request ID on success
        s1, h1, _ = anyio.run(lambda: _asgi_request(app, "GET", "/health"))
        self.assertEqual(s1, 200)
        UUID(h1["x-request-id"])
        self.assertIsNone(get_request_id())

        # 2. Invalid incoming X-Request-ID is replaced
        s2, h2, _ = anyio.run(
            lambda: _asgi_request(
                app,
                "GET",
                "/health",
                headers={"X-Request-ID": "bad\nid=forged"},
            )
        )
        self.assertEqual(s2, 200)
        self.assertNotIn("forged", h2["x-request-id"])
        UUID(h2["x-request-id"])

        # 3. Concurrent requests remain isolated
        results: list[tuple[str, str]] = []

        async def _worker(req_id: str) -> None:
            st, hdrs, _ = await _asgi_request(
                app, "GET", "/health", headers={"X-Request-ID": req_id}
            )
            self.assertEqual(st, 200)
            results.append((req_id, hdrs["x-request-id"]))

        async def _run_concurrent() -> None:
            async with anyio.create_task_group() as tg:
                for idx in range(6):
                    tg.start_soon(_worker, f"concurrent-req-{idx}")

        anyio.run(_run_concurrent)
        self.assertEqual(len(results), 6)
        for expected_id, returned_id in results:
            self.assertEqual(expected_id, returned_id)
        self.assertIsNone(get_request_id())

    def test_validation_404_and_unexpected_exception_responses(self) -> None:
        # 422 sanitized validation error (strips secret input echo)
        s_val, h_val, b_val = anyio.run(
            lambda: _asgi_request(
                app,
                "POST",
                "/api/v1/leads",
                json_body={
                    "name": "Bad Email",
                    "email": "not_an_email_secret_marker",
                    "company": "Test Co",
                    "requirements": "Test validation.",
                },
                headers={"X-Request-ID": "req-val-422"},
            )
        )
        self.assertEqual(s_val, 422)
        self.assertEqual(h_val["x-request-id"], "req-val-422")
        self.assertEqual(b_val["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(b_val["error"]["request_id"], "req-val-422")
        self.assertNotIn("not_an_email_secret_marker", json.dumps(b_val))
        self.assertTrue(all("input" not in item for item in b_val["detail"]))

        # 404 missing resource
        s_404, h_404, b_404 = anyio.run(
            lambda: _asgi_request(
                app,
                "GET",
                f"/api/v1/leads/{uuid4()}",
                headers={"X-Request-ID": "req-404"},
            )
        )
        self.assertEqual(s_404, 404)
        self.assertEqual(h_404["x-request-id"], "req-404")
        self.assertEqual(b_404["error"]["code"], "LEAD_NOT_FOUND")
        self.assertEqual(b_404["error"]["request_id"], "req-404")

        # Unexpected exception returns sanitized 500 without leaking secrets or tracebacks
        def _boom():
            raise RuntimeError("postgresql://lead_dev:TOP_SECRET_99@db/prod crashed")

        test_app = create_app()
        test_app.dependency_overrides[get_db] = _boom
        s_500, h_500, b_500 = anyio.run(
            lambda: _asgi_request(
                test_app,
                "GET",
                f"/api/v1/leads/{uuid4()}",
                headers={"X-Request-ID": "req-500"},
            )
        )
        self.assertEqual(s_500, 500)
        self.assertEqual(h_500["x-request-id"], "req-500")
        self.assertEqual(b_500["error"]["code"], "INTERNAL_SERVER_ERROR")
        self.assertEqual(b_500["error"]["request_id"], "req-500")
        self.assertNotIn("TOP_SECRET_99", json.dumps(b_500))
        self.assertNotIn("Traceback", json.dumps(b_500))

    def test_database_integrity_failure_rolls_back_cleanly(self) -> None:
        mock_db = MagicMock()
        mock_db.commit.side_effect = IntegrityError(
            "INSERT INTO leads", {}, Exception("secret_db_pw_123")
        )

        def _failing_db():
            try:
                yield mock_db
            except Exception:
                mock_db.rollback()
                raise
            finally:
                mock_db.close()

        app.dependency_overrides[get_db] = _failing_db
        s_code, _, body = anyio.run(
            lambda: _asgi_request(
                app,
                "POST",
                "/api/v1/leads",
                json_body={
                    "name": "DB Error",
                    "email": "dberr@example.com",
                    "company": "Fail Co",
                    "requirements": "Verify rollback.",
                },
            )
        )
        self.assertEqual(s_code, 500)
        self.assertEqual(body["error"]["code"], "DATABASE_ERROR")
        self.assertNotIn("secret_db_pw_123", json.dumps(body))
        mock_db.rollback.assert_called()
        mock_db.close.assert_called_once()

    def test_ollama_error_paths_and_request_id_propagation(self) -> None:
        lead_id = self._create_lead()
        captured_headers: list[dict] = []

        # 1. Connection failure -> 503 OLLAMA_UNAVAILABLE
        def _conn_handler(request: httpx.Request) -> httpx.Response:
            captured_headers.append(dict(request.headers))
            raise httpx.ConnectError("connection refused", request=request)

        client_conn = OllamaClient(base_url="http://127.0.0.1:11434", model="qwen2.5:1.5b")
        client_conn._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            headers={"X-Request-ID": get_request_id() or ""},
            transport=httpx.MockTransport(_conn_handler),
        )
        app.dependency_overrides[get_ollama_client] = lambda: client_conn
        s1, _, b1 = anyio.run(
            lambda: _asgi_request(
                app,
                "POST",
                f"/api/v1/leads/{lead_id}/qualify",
                headers={"X-Request-ID": "req-ollama-conn"},
            )
        )
        self.assertEqual(s1, 503)
        self.assertEqual(b1["error"]["code"], "OLLAMA_UNAVAILABLE")
        self.assertEqual(captured_headers[-1].get("x-request-id"), "req-ollama-conn")

        # 2. Timeout -> 504 OLLAMA_TIMEOUT
        def _timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        client_to = OllamaClient(base_url="http://127.0.0.1:11434", model="qwen2.5:1.5b")
        client_to._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_timeout_handler),
        )
        app.dependency_overrides[get_ollama_client] = lambda: client_to
        s2, _, b2 = anyio.run(lambda: _asgi_request(app, "POST", f"/api/v1/leads/{lead_id}/qualify"))
        self.assertEqual(s2, 504)
        self.assertEqual(b2["error"]["code"], "OLLAMA_TIMEOUT")

        # 3. Malformed JSON -> 502 OLLAMA_INVALID_RESPONSE
        def _bad_json_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"message": {"content": "{not-valid-json"}})

        client_bad = OllamaClient(
            base_url="http://127.0.0.1:11434",
            model="qwen2.5:1.5b",
            max_parse_retries=0,
        )
        client_bad._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_bad_json_handler),
        )
        app.dependency_overrides[get_ollama_client] = lambda: client_bad
        s3, _, b3 = anyio.run(lambda: _asgi_request(app, "POST", f"/api/v1/leads/{lead_id}/qualify"))
        self.assertEqual(s3, 502)
        self.assertEqual(b3["error"]["code"], "OLLAMA_INVALID_RESPONSE")

        # Failed inference must NOT have persisted an analysis
        s_an, _, _ = anyio.run(lambda: _asgi_request(app, "GET", f"/api/v1/leads/{lead_id}/analysis"))
        self.assertEqual(s_an, 404)

    def test_n8n_connection_failure_propagation_and_structured_logs(self) -> None:
        # Capture JSON logs and ensure no PII/secrets appear while correlation fields are present
        stream, handler = _capture_app_logs("json")
        try:
            lead_id = self._create_lead()
            # Mock Ollama once to qualify + score
            mock_ollama = MagicMock(spec=OllamaClient)
            mock_ollama.model = "qwen2.5:1.5b"
            from app.schemas.qualification import LeadAIAnalysis

            mock_ollama.generate_structured_analysis.return_value = LeadAIAnalysis.model_validate(
                {
                    "summary": "Needs workflow routing.",
                    "business_need": "Automated lead routing and triage.",
                    "use_cases": ["Workflow Automation"],
                    "buying_intent": "high",
                    "budget_min": 12000.0,
                    "budget_max": 12000.0,
                    "budget_currency": "USD",
                    "budget_clarity": "clear",
                    "timeline_days": 30,
                    "urgency": "high",
                    "requirements_clarity": "high",
                    "missing_information": [],
                    "recommended_next_action": "Call soon.",
                }
            )
            app.dependency_overrides[get_ollama_client] = lambda: mock_ollama
            sq, _, aq = anyio.run(
                lambda: _asgi_request(
                    app,
                    "POST",
                    f"/api/v1/leads/{lead_id}/qualify",
                    headers={"X-Request-ID": "req-qual-1"},
                )
            )
            self.assertEqual(sq, 201)
            ss, _, sc = anyio.run(
                lambda: _asgi_request(
                    app,
                    "POST",
                    f"/api/v1/leads/{lead_id}/score",
                    headers={"X-Request-ID": "req-score-1"},
                )
            )
            self.assertEqual(ss, 201)
        finally:
            logging.getLogger("app").removeHandler(handler)

        raw_logs = stream.getvalue()
        self.assertNotIn("step9.tester@example.com", raw_logs)
        self.assertNotIn("Verify structured logging and error handling.", raw_logs)

        log_records = [json.loads(line) for line in raw_logs.strip().splitlines() if line.strip()]
        qual_logs = [r for r in log_records if r.get("event") == "qualification.completed"]
        self.assertEqual(len(qual_logs), 1)
        self.assertEqual(qual_logs[0]["request_id"], "req-qual-1")
        self.assertEqual(qual_logs[0]["lead_id"], lead_id)
        self.assertEqual(qual_logs[0]["analysis_id"], aq["id"])

        score_logs = [r for r in log_records if r.get("event") == "scoring.completed"]
        self.assertEqual(len(score_logs), 1)
        self.assertEqual(score_logs[0]["request_id"], "req-score-1")
        self.assertEqual(score_logs[0]["score_id"], sc["id"])

        # n8n connection failure preserves retry semantics and X-Request-ID
        captured_n8n_headers: list[dict] = []

        def _n8n_fail(request: httpx.Request) -> httpx.Response:
            captured_n8n_headers.append(dict(request.headers))
            raise httpx.ConnectError("refused", request=request)

        n8n_client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret="n8n_test_secret_abc",
        )
        n8n_client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(_n8n_fail)
        )
        from app.core.logging import reset_request_context, start_request_context

        tok1, tok2 = start_request_context("req-n8n-corr")
        try:
            res = n8n_client.dispatch_event(
                payload={"event_id": "1"},
                idempotency_key="idem-1",
            )
        finally:
            reset_request_context(tok1, tok2)
        self.assertFalse(res.accepted)
        self.assertTrue(res.retryable)
        self.assertEqual(res.error_code, "N8N_CONNECTION_ERROR")
        self.assertEqual(captured_n8n_headers[0].get("x-request-id"), "req-n8n-corr")

    def test_health_and_readiness_endpoints_behavior(self) -> None:
        settings = get_settings()
        # 1. /health always lightweight 200
        sh, _, bh = anyio.run(lambda: _asgi_request(app, "GET", "/health"))
        self.assertEqual(sh, 200)
        self.assertEqual(bh["status"], "healthy")

        # 2. /ready with DB up, Ollama down, n8n up -> 200 degraded
        with (
            patch("app.services.readiness_service.get_engine", return_value=self.test_engine),
            patch(
                "app.services.readiness_service.check_ollama_readiness",
                side_effect=lambda _s: __import__(
                    "app.schemas.system", fromlist=["DependencyReadiness"]
                ).DependencyReadiness(
                    status="unavailable",
                    essential=False,
                    latency_ms=1.0,
                    detail="Ollama service is unreachable.",
                ),
            ),
            patch(
                "app.services.readiness_service.check_n8n_readiness",
                side_effect=lambda _s: __import__(
                    "app.schemas.system", fromlist=["DependencyReadiness"]
                ).DependencyReadiness(
                    status="up",
                    essential=False,
                    latency_ms=1.0,
                    detail="n8n health endpoint reachable.",
                ),
            ),
        ):
            sr_deg, _, br_deg = anyio.run(lambda: _asgi_request(app, "GET", "/ready"))
            self.assertEqual(sr_deg, 200)
            self.assertEqual(br_deg["status"], "degraded")
            self.assertEqual(br_deg["dependencies"]["postgresql"]["status"], "up")
            self.assertEqual(br_deg["dependencies"]["ollama"]["status"], "unavailable")

        # 3. /ready with DB down -> 503 not_ready without leaking credentials
        bad_settings = Settings(
            _env_file=None,
            DATABASE_URL="postgresql+psycopg://lead_dev:SECRET_PG_PASS@127.0.0.1:5432/lead_management",
        )
        broken_engine = MagicMock()
        broken_engine.connect.side_effect = RuntimeError("SECRET_PG_PASS leaked")
        app.dependency_overrides[get_settings] = lambda: bad_settings
        with (
            patch("app.services.readiness_service.get_engine", return_value=broken_engine),
            patch(
                "app.services.readiness_service.check_ollama_readiness",
                side_effect=lambda _s: __import__(
                    "app.schemas.system", fromlist=["DependencyReadiness"]
                ).DependencyReadiness(status="up", essential=False, latency_ms=1.0),
            ),
            patch(
                "app.services.readiness_service.check_n8n_readiness",
                side_effect=lambda _s: __import__(
                    "app.schemas.system", fromlist=["DependencyReadiness"]
                ).DependencyReadiness(status="up", essential=False, latency_ms=1.0),
            ),
        ):
            sr_down, _, br_down = anyio.run(lambda: _asgi_request(app, "GET", "/ready"))
            self.assertEqual(sr_down, 503)
            self.assertEqual(br_down["status"], "not_ready")
            self.assertNotIn("SECRET_PG_PASS", json.dumps(br_down))
            self.assertEqual(settings.APP_NAME, br_down["application"])


if __name__ == "__main__":
    unittest.main()
