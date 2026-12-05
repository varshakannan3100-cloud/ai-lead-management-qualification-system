"""Tests for Step 3/4 Lead Submission API (`POST /api/v1/leads`) backed by PostgreSQL."""

from datetime import datetime, timezone
import json
import unittest
from uuid import UUID

from alembic import command
from alembic.config import Config
import anyio
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.models.lead import Lead
from app.db.session import create_db_engine, get_db
from app.main import app


async def _asgi_http(
    method: str,
    path: str,
    body: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Send an ASGI HTTP request directly to the FastAPI app."""
    request_headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
    if headers:
        request_headers.extend(headers)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": request_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_messages: list[dict] = []
    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent_messages.append(message)

    await app(scope, receive, send)

    start_msg = next(msg for msg in sent_messages if msg["type"] == "http.response.start")
    resp_body = b"".join(
        msg.get("body", b"") for msg in sent_messages if msg["type"] == "http.response.body"
    )
    resp_headers = {
        k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start_msg["headers"]
    }
    return start_msg["status"], resp_headers, resp_body


def _post_lead(payload: dict) -> tuple[int, dict]:
    """Send a JSON POST request to `/api/v1/leads` and return (status, json_body)."""
    raw = json.dumps(payload).encode("utf-8")
    status, _, resp_body = anyio.run(
        _asgi_http,
        "POST",
        "/api/v1/leads",
        raw,
        [(b"content-type", b"application/json")],
    )
    return status, json.loads(resp_body)


class TestLeadSubmissionAPI(unittest.TestCase):
    """Verify lead validation, PostgreSQL persistence, response schema, and OpenAPI docs."""

    @classmethod
    def setUpClass(cls) -> None:
        settings = get_settings()
        if not settings.TEST_DATABASE_URL:
            raise RuntimeError("TEST_DATABASE_URL must be configured for PostgreSQL tests.")
        if settings.TEST_DATABASE_URL == settings.DATABASE_URL:
            raise RuntimeError("TEST_DATABASE_URL must be isolated from development DATABASE_URL.")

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

        def override_get_db():
            db = cls.TestSessionLocal()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db

    @classmethod
    def tearDownClass(cls) -> None:
        app.dependency_overrides.clear()
        cls.test_engine.dispose()

    def setUp(self) -> None:
        with self.TestSessionLocal() as db:
            db.execute(text("DELETE FROM leads"))
            db.commit()

    def test_submit_lead_success_full_payload_and_persists_in_postgres(self) -> None:
        payload = {
            "name": "  Priya Nair  ",
            "email": "  Priya.Nair@AcmeCloud.io  ",
            "company": "  Acme Cloud  ",
            "industry": "  B2B SaaS  ",
            "requirements": "  Need AI lead qualification and n8n alerts.  ",
            "budget": "  $5,000 - $10,000  ",
            "timeline": "  Within 30 days  ",
        }
        status, data = _post_lead(payload)

        self.assertEqual(status, 201)
        self.assertEqual(
            set(data.keys()),
            {
                "id",
                "name",
                "email",
                "company",
                "industry",
                "requirements",
                "budget",
                "timeline",
                "status",
                "created_at",
            },
        )
        parsed_uuid = UUID(data["id"])
        self.assertEqual(str(parsed_uuid), data["id"])
        self.assertEqual(data["name"], "Priya Nair")
        self.assertEqual(data["email"], "priya.nair@acmecloud.io")
        self.assertEqual(data["company"], "Acme Cloud")
        self.assertEqual(data["industry"], "B2B SaaS")
        self.assertEqual(data["requirements"], "Need AI lead qualification and n8n alerts.")
        self.assertEqual(data["budget"], "$5,000 - $10,000")
        self.assertEqual(data["timeline"], "Within 30 days")
        self.assertEqual(data["status"], "new")

        created_at = datetime.fromisoformat(data["created_at"])
        self.assertIsNotNone(created_at.tzinfo)
        self.assertEqual(created_at.utcoffset(), timezone.utc.utcoffset(None))

        # Verify actual row in PostgreSQL test database using a fresh session
        with self.TestSessionLocal() as db:
            stored = db.get(Lead, parsed_uuid)
            self.assertIsNotNone(stored)
            assert stored is not None
            self.assertEqual(stored.name, "Priya Nair")
            self.assertEqual(stored.email, "priya.nair@acmecloud.io")
            self.assertEqual(stored.status, "new")
            self.assertIsNotNone(stored.created_at.tzinfo)

    def test_submit_lead_required_only_and_unique_uuids(self) -> None:
        payload = {
            "name": "Arjun Mehta",
            "email": "arjun@finscale.in",
            "company": "FinScale",
            "requirements": "Automate inbound demo triage.",
            "industry": "   ",
        }
        status_1, data_1 = _post_lead(payload)
        status_2, data_2 = _post_lead(payload)

        self.assertEqual(status_1, 201)
        self.assertEqual(status_2, 201)
        self.assertNotEqual(data_1["id"], data_2["id"])
        self.assertIsNone(data_1["industry"])
        self.assertIsNone(data_1["budget"])
        self.assertIsNone(data_1["timeline"])
        self.assertEqual(data_1["status"], "new")

        with self.TestSessionLocal() as db:
            count = db.execute(text("SELECT COUNT(*) FROM leads")).scalar_one()
            self.assertEqual(count, 2)

    def test_missing_required_fields_returns_422(self) -> None:
        status, data = _post_lead({"name": "Incomplete Lead"})
        self.assertEqual(status, 422)
        missing_fields = {err["loc"][-1] for err in data["detail"]}
        self.assertEqual(missing_fields, {"email", "company", "requirements"})

    def test_invalid_emails_return_422(self) -> None:
        invalid_emails = [
            "plainaddress",
            "user@",
            "@example.com",
            "user@domain",
            "user@domain..com",
            "user name@example.com",
            "user@domain.123",
        ]
        for bad_email in invalid_emails:
            with self.subTest(email=bad_email):
                status, data = _post_lead(
                    {
                        "name": "Test User",
                        "email": bad_email,
                        "company": "Test Corp",
                        "requirements": "Testing validation.",
                    }
                )
                self.assertEqual(status, 422)
                self.assertIn("detail", data)
                self.assertNotIn("Traceback", json.dumps(data))

    def test_empty_required_strings_return_422(self) -> None:
        base = {
            "name": "Valid Name",
            "email": "valid@example.com",
            "company": "Valid Co",
            "requirements": "Valid requirements",
        }
        for field_name, empty_val in [
            ("name", ""),
            ("name", "   "),
            ("company", ""),
            ("company", "  \t "),
            ("requirements", ""),
            ("requirements", "   "),
        ]:
            with self.subTest(field=field_name, value=empty_val):
                payload = {**base, field_name: empty_val}
                status, _ = _post_lead(payload)
                self.assertEqual(status, 422)

    def test_invalid_data_types_return_422(self) -> None:
        invalid_payloads = [
            {
                "name": 12345,
                "email": "valid@example.com",
                "company": "Valid Co",
                "requirements": "Valid requirements",
            },
            {
                "name": "Valid Name",
                "email": "valid@example.com",
                "company": True,
                "requirements": "Valid requirements",
            },
            {
                "name": "Valid Name",
                "email": "valid@example.com",
                "company": "Valid Co",
                "requirements": ["bullet 1"],
            },
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                status, _ = _post_lead(payload)
                self.assertEqual(status, 422)

    def test_extra_fields_rejected_with_422(self) -> None:
        status, data = _post_lead(
            {
                "name": "Priya Nair",
                "email": "priya@acmecloud.io",
                "company": "Acme Cloud",
                "requirements": "Lead routing automation.",
                "unexpected_admin_flag": True,
            }
        )
        self.assertEqual(status, 422)
        self.assertTrue(
            any(err["type"] == "extra_forbidden" for err in data["detail"])
        )

    def test_openapi_includes_lead_endpoint_and_schemas(self) -> None:
        status, _, body = anyio.run(_asgi_http, "GET", "/openapi.json")
        self.assertEqual(status, 200)
        schema = json.loads(body)

        self.assertIn("/api/v1/leads", schema["paths"])
        post_op = schema["paths"]["/api/v1/leads"]["post"]
        self.assertIn("201", post_op["responses"])

        components = schema["components"]["schemas"]
        self.assertIn("LeadCreate", components)
        self.assertIn("LeadResponse", components)


if __name__ == "__main__":
    unittest.main()
