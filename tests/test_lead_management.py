"""Comprehensive tests for Step 5 Lead Management (GET, filter, search, sort, pagination, PATCH)."""

from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import MagicMock
from urllib.parse import urlencode
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import anyio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.models.lead import Lead
from app.db.session import create_db_engine, get_db
from app.main import app
from app.schemas.lead import LeadStatus, LeadUpdate
from app.services.lead_service import update_lead


async def _asgi_request(
    method: str,
    path: str,
    query_params: dict[str, str | int] | None = None,
    json_body: dict | None = None,
) -> tuple[int, dict]:
    """Send an ASGI HTTP request directly to FastAPI and parse JSON response."""
    query_string = urlencode(query_params or {}).encode("ascii")
    raw_body = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    headers = [(b"host", b"testserver")]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query_string,
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_messages: list[dict] = []
    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent_messages.append(message)

    await app(scope, receive, send)
    start_msg = next(msg for msg in sent_messages if msg["type"] == "http.response.start")
    body_bytes = b"".join(
        msg.get("body", b"") for msg in sent_messages if msg["type"] == "http.response.body"
    )
    return start_msg["status"], json.loads(body_bytes)


def _call_api(
    method: str,
    path: str,
    query_params: dict[str, str | int] | None = None,
    json_body: dict | None = None,
) -> tuple[int, dict]:
    """Synchronous wrapper for ASGI HTTP calls inside unittest."""
    return anyio.run(_asgi_request, method, path, query_params, json_body)


class TestLeadManagementAPI(unittest.TestCase):
    """Verify Step 5 lead retrieval, listing, filtering, search, sorting, and PATCH updates."""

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

    def _seed_leads(self) -> list[Lead]:
        """Insert a deterministic set of 5 synthetic leads into `lead_management_test`."""
        base_time = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        rows = [
            Lead(
                id=uuid4(),
                name="Alice Vance",
                email="alice@acmecloud.io",
                company="Acme Cloud",
                industry="B2B SaaS",
                requirements="Automate 100% of inbound lead routing.",
                budget="$10,000",
                timeline="30 days",
                status=LeadStatus.NEW.value,
                created_at=base_time + timedelta(hours=1),
            ),
            Lead(
                id=uuid4(),
                name="Bob Rivera",
                email="bob@finscale.in",
                company="FinScale",
                industry="FinTech",
                requirements="Need CRM integration for 100x growth.",
                budget="$5,000",
                timeline="60 days",
                status=LeadStatus.CONTACTED.value,
                created_at=base_time + timedelta(hours=2),
            ),
            Lead(
                id=uuid4(),
                name="Charlie Patel",
                email="charlie@acmecloud.io",
                company="Acme Cloud",
                industry="B2B SaaS",
                requirements="AI qualification workflow and email alerts.",
                budget="$25,000",
                timeline="Immediate",
                status=LeadStatus.QUALIFIED.value,
                created_at=base_time + timedelta(hours=3),
            ),
            Lead(
                id=uuid4(),
                name="Diana Kim",
                email="diana@medtech.org",
                company="MedTech Labs",
                industry="Healthcare",
                requirements="HIPAA_ready intake pipeline.",
                budget=None,
                timeline=None,
                status=LeadStatus.CONVERTED.value,
                created_at=base_time + timedelta(hours=4),
            ),
            Lead(
                id=uuid4(),
                name="Evan Brooks",
                email="evan@retailpulse.com",
                company="RetailPulse",
                industry="E-Commerce",
                requirements="Explore chatbot automation options.",
                budget="$1,000",
                timeline="Q3",
                status=LeadStatus.REJECTED.value,
                created_at=base_time + timedelta(hours=5),
            ),
        ]
        with self.TestSessionLocal() as db:
            db.add_all(rows)
            db.commit()
        return rows

    def test_get_lead_by_id_success_missing_and_invalid_uuid(self) -> None:
        seeded = self._seed_leads()
        target = seeded[0]

        status_ok, data = _call_api("GET", f"/api/v1/leads/{target.id}")
        self.assertEqual(status_ok, 200)
        self.assertEqual(data["id"], str(target.id))
        self.assertEqual(data["name"], "Alice Vance")
        self.assertEqual(data["status"], "new")

        status_missing, missing_body = _call_api("GET", f"/api/v1/leads/{uuid4()}")
        self.assertEqual(status_missing, 404)
        self.assertEqual(missing_body["detail"], "Lead not found.")
        self.assertEqual(missing_body["error"]["code"], "LEAD_NOT_FOUND")
        self.assertEqual(missing_body["error"]["message"], "Lead not found.")
        self.assertTrue(missing_body["error"]["request_id"])

        status_invalid, _ = _call_api("GET", "/api/v1/leads/not-a-valid-uuid")
        self.assertEqual(status_invalid, 422)

    def test_list_leads_empty_and_pagination(self) -> None:
        status_empty, empty_data = _call_api("GET", "/api/v1/leads")
        self.assertEqual(status_empty, 200)
        self.assertEqual(
            empty_data,
            {"items": [], "total": 0, "page": 1, "page_size": 20, "total_pages": 0},
        )

        self._seed_leads()

        status_p1, p1 = _call_api("GET", "/api/v1/leads", {"page": 1, "page_size": 2})
        self.assertEqual(status_p1, 200)
        self.assertEqual(p1["total"], 5)
        self.assertEqual(p1["page"], 1)
        self.assertEqual(p1["page_size"], 2)
        self.assertEqual(p1["total_pages"], 3)
        self.assertEqual([item["name"] for item in p1["items"]], ["Evan Brooks", "Diana Kim"])

        status_p3, p3 = _call_api("GET", "/api/v1/leads", {"page": 3, "page_size": 2})
        self.assertEqual(status_p3, 200)
        self.assertEqual([item["name"] for item in p3["items"]], ["Alice Vance"])

        status_oob, oob = _call_api("GET", "/api/v1/leads", {"page": 10, "page_size": 2})
        self.assertEqual(status_oob, 200)
        self.assertEqual(oob["items"], [])
        self.assertEqual(oob["total"], 5)
        self.assertEqual(oob["total_pages"], 3)

    def test_invalid_pagination_and_filter_parameters_return_422(self) -> None:
        for params in [
            {"page": 0},
            {"page": -1},
            {"page_size": 0},
            {"page_size": 101},
            {"status": "hot"},
            {"company": ""},
            {"company": "   "},
            {"search": "   "},
            {"sort_by": "password"},
            {"sort_order": "random"},
        ]:
            with self.subTest(params=params):
                status_code, _ = _call_api("GET", "/api/v1/leads", params)
                self.assertEqual(status_code, 422)

    def test_combined_filters_case_insensitive_exact_match(self) -> None:
        self._seed_leads()

        status_code, data = _call_api(
            "GET",
            "/api/v1/leads",
            {
                "status": "qualified",
                "industry": "b2b saas",
                "company": "acme cloud",
                "email": "CHARLIE@ACMECLOUD.IO",
            },
        )
        self.assertEqual(status_code, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["name"], "Charlie Patel")

        # Partial company should not match exact case-insensitive filter
        status_partial, partial_data = _call_api("GET", "/api/v1/leads", {"company": "Acme"})
        self.assertEqual(status_partial, 200)
        self.assertEqual(partial_data["total"], 0)

    def test_search_case_insensitive_and_literal_wildcards(self) -> None:
        self._seed_leads()

        # Case-insensitive search across requirements
        status_s1, d1 = _call_api("GET", "/api/v1/leads", {"search": "WORKFLOW"})
        self.assertEqual(status_s1, 200)
        self.assertEqual(d1["total"], 1)
        self.assertEqual(d1["items"][0]["name"], "Charlie Patel")

        # Literal '%' must NOT match '100x growth'
        status_pct, pct_data = _call_api("GET", "/api/v1/leads", {"search": "100%"})
        self.assertEqual(status_pct, 200)
        self.assertEqual(pct_data["total"], 1)
        self.assertEqual(pct_data["items"][0]["name"], "Alice Vance")

        # Literal '_' must NOT act as single-char wildcard
        status_under, under_data = _call_api("GET", "/api/v1/leads", {"search": "HIPAA_ready"})
        self.assertEqual(status_under, 200)
        self.assertEqual(under_data["total"], 1)
        self.assertEqual(under_data["items"][0]["name"], "Diana Kim")

    def test_sorting_allowlist_and_stable_secondary_order(self) -> None:
        self._seed_leads()

        status_name, by_name = _call_api(
            "GET", "/api/v1/leads", {"sort_by": "name", "sort_order": "asc"}
        )
        self.assertEqual(status_name, 200)
        self.assertEqual(
            [item["name"] for item in by_name["items"]],
            ["Alice Vance", "Bob Rivera", "Charlie Patel", "Diana Kim", "Evan Brooks"],
        )

        # Both Charlie (hour 3) and Alice (hour 1) belong to Acme Cloud -> newer created_at first
        status_company, by_company = _call_api(
            "GET",
            "/api/v1/leads",
            {"company": "Acme Cloud", "sort_by": "company", "sort_order": "asc"},
        )
        self.assertEqual(status_company, 200)
        self.assertEqual(
            [item["name"] for item in by_company["items"]],
            ["Charlie Patel", "Alice Vance"],
        )

    def test_patch_lead_status_partial_updates_and_explicit_nulls(self) -> None:
        target = self._seed_leads()[0]

        # Valid status and partial field update
        for next_status in ["contacted", "qualified", "converted", "rejected"]:
            status_code, body = _call_api(
                "PATCH",
                f"/api/v1/leads/{target.id}",
                json_body={"status": next_status},
            )
            self.assertEqual(status_code, 200)
            self.assertEqual(body["status"], next_status)
            self.assertEqual(body["name"], "Alice Vance")

        # Explicit null clears nullable fields, preserves omitted fields
        status_null, cleared = _call_api(
            "PATCH",
            f"/api/v1/leads/{target.id}",
            json_body={"industry": None, "budget": "   ", "timeline": "Q4 2027"},
        )
        self.assertEqual(status_null, 200)
        self.assertIsNone(cleared["industry"])
        self.assertIsNone(cleared["budget"])
        self.assertEqual(cleared["timeline"], "Q4 2027")
        self.assertEqual(cleared["company"], "Acme Cloud")

        # Confirm persistence in a fresh PostgreSQL session
        with self.TestSessionLocal() as db:
            persisted = db.get(Lead, target.id)
            self.assertIsNotNone(persisted)
            assert persisted is not None
            self.assertEqual(persisted.status, "rejected")
            self.assertIsNone(persisted.industry)
            self.assertIsNone(persisted.budget)
            self.assertEqual(persisted.timeline, "Q4 2027")

    def test_patch_validation_errors_and_missing_lead(self) -> None:
        target = self._seed_leads()[0]

        # Empty body
        s_empty, _ = _call_api("PATCH", f"/api/v1/leads/{target.id}", json_body={})
        self.assertEqual(s_empty, 422)

        # Invalid status
        s_status, _ = _call_api(
            "PATCH", f"/api/v1/leads/{target.id}", json_body={"status": "hot"}
        )
        self.assertEqual(s_status, 422)

        # Null on non-nullable fields
        for non_nullable in ["name", "email", "company", "requirements", "status"]:
            with self.subTest(field=non_nullable):
                s_null, _ = _call_api(
                    "PATCH",
                    f"/api/v1/leads/{target.id}",
                    json_body={non_nullable: None},
                )
                self.assertEqual(s_null, 422)

        # Immutable fields & extra fields rejected
        for bad_body in [
            {"id": str(uuid4())},
            {"created_at": "2026-01-01T00:00:00Z"},
            {"unknown_field": "nope"},
        ]:
            with self.subTest(bad_body=bad_body):
                s_bad, _ = _call_api(
                    "PATCH", f"/api/v1/leads/{target.id}", json_body=bad_body
                )
                self.assertEqual(s_bad, 422)

        # Missing lead -> 404
        s_missing, _ = _call_api(
            "PATCH", f"/api/v1/leads/{uuid4()}", json_body={"status": "contacted"}
        )
        self.assertEqual(s_missing, 404)

        # Invalid UUID -> 422
        s_uuid, _ = _call_api(
            "PATCH", "/api/v1/leads/bad-uuid", json_body={"status": "contacted"}
        )
        self.assertEqual(s_uuid, 422)

    def test_postgres_check_constraint_rejects_invalid_status(self) -> None:
        target = self._seed_leads()[0]
        with self.TestSessionLocal() as db:
            lead = db.get(Lead, target.id)
            assert lead is not None
            lead.status = "invalid_status"
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()

    def test_update_lead_rolls_back_on_commit_failure(self) -> None:
        target = self._seed_leads()[0]
        mock_db = MagicMock()
        with self.TestSessionLocal() as real_db:
            persisted = real_db.get(Lead, target.id)
        mock_db.get.return_value = persisted
        mock_db.commit.side_effect = OperationalError("UPDATE leads ...", {}, Exception("err"))

        with self.assertRaises(OperationalError):
            update_lead(mock_db, target.id, LeadUpdate(status=LeadStatus.QUALIFIED))
        mock_db.rollback.assert_called_once()

    def test_endpoints_return_sanitized_500_on_db_failure(self) -> None:
        failing_db = MagicMock()
        failing_db.execute.side_effect = OperationalError(
            "SELECT ...", {}, Exception("postgresql://lead_dev:secret@host")
        )
        failing_db.get.side_effect = OperationalError(
            "SELECT ...", {}, Exception("postgresql://lead_dev:secret@host")
        )

        def failing_override():
            yield failing_db

        prev = app.dependency_overrides.get(get_db)
        app.dependency_overrides[get_db] = failing_override
        try:
            for method, path, body in [
                ("GET", "/api/v1/leads", None),
                ("GET", f"/api/v1/leads/{uuid4()}", None),
                ("PATCH", f"/api/v1/leads/{uuid4()}", {"status": "contacted"}),
            ]:
                with self.subTest(method=method, path=path):
                    code, resp = _call_api(method, path, json_body=body)
                    self.assertEqual(code, 500)
                    self.assertIn("Please try again later.", resp["detail"])
                    self.assertNotIn("secret", json.dumps(resp))
                    self.assertNotIn("SELECT", json.dumps(resp))
        finally:
            if prev is not None:
                app.dependency_overrides[get_db] = prev
            else:
                app.dependency_overrides.pop(get_db, None)

    def test_openapi_documents_all_lead_management_endpoints(self) -> None:
        status_code, schema = _call_api("GET", "/openapi.json")
        self.assertEqual(status_code, 200)

        paths = schema["paths"]
        self.assertIn("get", paths["/api/v1/leads"])
        self.assertIn("post", paths["/api/v1/leads"])
        self.assertIn("/api/v1/leads/{lead_id}", paths)
        self.assertIn("get", paths["/api/v1/leads/{lead_id}"])
        self.assertIn("patch", paths["/api/v1/leads/{lead_id}"])

        components = schema["components"]["schemas"]
        for expected in ["LeadCreate", "LeadUpdate", "LeadResponse", "PaginatedLeadsResponse", "LeadStatus"]:
            self.assertIn(expected, components)


if __name__ == "__main__":
    unittest.main()
