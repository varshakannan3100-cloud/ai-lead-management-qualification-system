"""Database configuration, ORM model, PostgreSQL persistence, and rollback tests."""

from datetime import datetime, timezone
import json
import os
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
import anyio
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.db.models.lead import Lead
from app.db.session import create_db_engine, get_db
from app.main import app
from app.schemas.lead import LeadCreate
from app.services.lead_service import create_lead


async def _post_raw(path: str, payload: dict) -> tuple[int, dict]:
    """Send a JSON POST request to the FastAPI ASGI app."""
    raw = json.dumps(payload).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_messages: list[dict] = []
    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent_messages.append(message)

    await app(scope, receive, send)
    start_msg = next(m for m in sent_messages if m["type"] == "http.response.start")
    body = b"".join(
        m.get("body", b"") for m in sent_messages if m["type"] == "http.response.body"
    )
    return start_msg["status"], json.loads(body)


class TestDatabaseConfig(unittest.TestCase):
    """Verify database URL validation and credential safety."""

    def tearDown(self) -> None:
        get_settings.cache_clear()

    def test_rejects_non_postgres_database_url_without_leaking_secret(self) -> None:
        secret_marker = "super_secret_token_xyz"
        with patch.dict(
            os.environ,
            {"DATABASE_URL": f"sqlite:///./{secret_marker}.db"},
            clear=False,
        ):
            get_settings.cache_clear()
            with self.assertRaises(RuntimeError) as ctx:
                get_settings()
            self.assertIn("DATABASE_URL", str(ctx.exception))
            self.assertNotIn(secret_marker, str(ctx.exception))

    def test_settings_repr_hides_database_credentials(self) -> None:
        secret_pw = "secret_pw_do_not_expose"
        settings = Settings(
            _env_file=None,
            DATABASE_URL=f"postgresql+psycopg://lead_dev:{secret_pw}@127.0.0.1:5432/lead_management",
            TEST_DATABASE_URL=f"postgresql+psycopg://lead_test:{secret_pw}@127.0.0.1:5432/lead_management_test",
        )
        self.assertNotIn(secret_pw, repr(settings))

    def test_require_database_url_raises_when_missing(self) -> None:
        settings = Settings(_env_file=None, DATABASE_URL=None)
        with self.assertRaises(RuntimeError) as ctx:
            settings.require_database_url()
        self.assertIn("DATABASE_URL", str(ctx.exception))


class TestPostgresPersistence(unittest.TestCase):
    """Verify PostgreSQL schema, Lead model persistence, optional fields, and rollback."""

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

    @classmethod
    def tearDownClass(cls) -> None:
        cls.test_engine.dispose()

    def setUp(self) -> None:
        with self.TestSessionLocal() as db:
            db.execute(text("DELETE FROM leads"))
            db.commit()

    def test_alembic_schema_has_expected_columns_and_indexes(self) -> None:
        inspector = inspect(self.test_engine)
        self.assertIn("leads", inspector.get_table_names())

        columns = {col["name"]: col for col in inspector.get_columns("leads")}
        self.assertEqual(
            set(columns.keys()),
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
        self.assertFalse(columns["name"]["nullable"])
        self.assertFalse(columns["email"]["nullable"])
        self.assertFalse(columns["company"]["nullable"])
        self.assertTrue(columns["industry"]["nullable"])
        self.assertFalse(columns["requirements"]["nullable"])
        self.assertTrue(columns["budget"]["nullable"])
        self.assertTrue(columns["timeline"]["nullable"])
        self.assertFalse(columns["status"]["nullable"])
        self.assertFalse(columns["created_at"]["nullable"])

        indexes = {idx["name"]: idx for idx in inspector.get_indexes("leads")}
        self.assertIn("ix_leads_email", indexes)
        self.assertFalse(indexes["ix_leads_email"]["unique"])
        self.assertIn("ix_leads_status", indexes)
        self.assertIn("ix_leads_created_at", indexes)

    def test_create_lead_persists_uuid_utc_timestamp_and_optional_fields(self) -> None:
        payload = LeadCreate(
            name="Kavya Rao",
            email="kavya@nexusops.ai",
            company="NexusOps",
            requirements="Evaluate AI lead triage.",
        )
        with self.TestSessionLocal() as db:
            created = create_lead(db, payload)
            created_id = created.id

        with self.TestSessionLocal() as verify_db:
            fetched = verify_db.get(Lead, created_id)
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.name, "Kavya Rao")
            self.assertEqual(fetched.email, "kavya@nexusops.ai")
            self.assertIsNone(fetched.industry)
            self.assertIsNone(fetched.budget)
            self.assertIsNone(fetched.timeline)
            self.assertEqual(fetched.status, "new")
            self.assertEqual(fetched.created_at.utcoffset(), timezone.utc.utcoffset(None))

    def test_duplicate_email_is_allowed(self) -> None:
        payload = LeadCreate(
            name="Repeat Contact",
            email="repeat@example.com",
            company="Repeat Corp",
            requirements="Second inquiry from same email.",
        )
        with self.TestSessionLocal() as db:
            first = create_lead(db, payload)
            second = create_lead(db, payload)
            self.assertNotEqual(first.id, second.id)

        with self.TestSessionLocal() as db:
            count = db.execute(
                text("SELECT COUNT(*) FROM leads WHERE email = :email"),
                {"email": "repeat@example.com"},
            ).scalar_one()
            self.assertEqual(count, 2)

    def test_transaction_rollback_on_integrity_error(self) -> None:
        fixed_id = uuid4()
        with self.TestSessionLocal() as db:
            db.add(
                Lead(
                    id=fixed_id,
                    name="Original Lead",
                    email="orig@example.com",
                    company="Orig Co",
                    requirements="Initial row.",
                    status="new",
                    created_at=datetime.now(timezone.utc),
                )
            )
            db.commit()

        # Attempt a multi-statement transaction whose second insert violates primary key
        with self.TestSessionLocal() as db:
            try:
                db.add(
                    Lead(
                        id=uuid4(),
                        name="Should Rollback",
                        email="rollback@example.com",
                        company="Rollback Co",
                        requirements="Should not remain after rollback.",
                        status="new",
                        created_at=datetime.now(timezone.utc),
                    )
                )
                db.add(
                    Lead(
                        id=fixed_id,
                        name="Duplicate PK",
                        email="dup@example.com",
                        company="Dup Co",
                        requirements="Triggers IntegrityError.",
                        status="new",
                        created_at=datetime.now(timezone.utc),
                    )
                )
                db.commit()
                self.fail("Expected IntegrityError for duplicate primary key.")
            except IntegrityError:
                db.rollback()

            # Session remains clean and uncommitted row did not persist
            count = db.execute(text("SELECT COUNT(*) FROM leads")).scalar_one()
            self.assertEqual(count, 1)

    def test_api_returns_sanitized_500_on_database_failure(self) -> None:
        failing_session = MagicMock()
        failing_session.commit.side_effect = OperationalError(
            "INSERT INTO leads ...", {}, Exception("postgresql://lead_dev:secret_pw@db")
        )

        def failing_get_db():
            yield failing_session

        previous_override = app.dependency_overrides.get(get_db)
        app.dependency_overrides[get_db] = failing_get_db
        try:
            status_code, body = anyio.run(
                _post_raw,
                "/api/v1/leads",
                {
                    "name": "Failure Case",
                    "email": "fail@example.com",
                    "company": "Fail Corp",
                    "requirements": "Verify error sanitization.",
                },
            )
        finally:
            if previous_override is not None:
                app.dependency_overrides[get_db] = previous_override
            else:
                app.dependency_overrides.pop(get_db, None)

        self.assertEqual(status_code, 500)
        self.assertEqual(
            body["detail"],
            "Failed to save lead. Please try again later.",
        )
        self.assertEqual(body["error"]["code"], "DATABASE_ERROR")
        self.assertEqual(body["error"]["message"], "Failed to save lead. Please try again later.")
        self.assertTrue(body["error"]["request_id"])
        failing_session.rollback.assert_called_once()
        self.assertNotIn("secret_pw", json.dumps(body))
        self.assertNotIn("INSERT INTO", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
