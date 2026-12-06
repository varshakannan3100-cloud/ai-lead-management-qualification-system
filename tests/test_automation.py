"""Comprehensive tests for Step 8 n8n Automation, Outbox, Auth, Retries, and Eligibility."""

from datetime import datetime, timedelta, timezone
import json
import os
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
import anyio
import httpx
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import clear_correlation_context
from app.core.prompts.lead_qualification import LeadInferenceInput, compute_lead_fingerprint
from app.db.models.automation_event import AutomationEvent
from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis
from app.db.models.lead_score import LeadScore
from app.db.session import create_db_engine, get_db, get_session_factory
from app.main import app
from app.schemas.automation import (
    AutomationEventStatus,
    AutomationEventType,
    AutomationWorkflowType,
    validate_status_transition,
)
from app.services.automation_service import (
    claim_event_for_dispatch,
    compute_idempotency_key,
    dispatch_automation_event,
    recover_interrupted_events,
)
from app.services.n8n_client import N8nWebhookClient, get_n8n_client, sign_webhook_payload

_TEST_CALLBACK_SECRET = "test_only_callback_secret_not_real"
_TEST_WEBHOOK_SECRET = "test_only_webhook_secret_not_real"


async def _asgi_call(
    method: str,
    path: str,
    json_body: dict | None = None,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict]:
    raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    req_headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
    if json_body is not None:
        req_headers.append((b"content-type", b"application/json"))
    if headers:
        req_headers.extend(headers)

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
    sent_req = False

    async def receive() -> dict:
        nonlocal sent_req
        if not sent_req:
            sent_req = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg: dict) -> None:
        sent.append(msg)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], json.loads(body)


def _call_api(
    method: str,
    path: str,
    json_body: dict | None = None,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict]:
    return anyio.run(_asgi_call, method, path, json_body, headers)


def _auth_headers(secret: str = _TEST_CALLBACK_SECRET, offset_sec: int = 0) -> list[tuple[bytes, bytes]]:
    ts = str(int(time.time()) + offset_sec).encode("ascii")
    return [
        (b"x-automation-secret", secret.encode("utf-8")),
        (b"x-automation-timestamp", ts),
    ]


class TestN8nClientAndStateMachine(unittest.TestCase):
    """Unit tests for N8nWebhookClient transport classification and state transitions."""

    def test_webhook_client_auth_headers_and_outcomes(self) -> None:
        captured: dict = {}

        def ok_handler(request: httpx.Request) -> httpx.Response:
            captured["headers"] = dict(request.headers)
            captured["body"] = request.content
            return httpx.Response(202, json={"execution_id": "exec-123"})

        client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        client._new_http_client = lambda: httpx.Client(transport=httpx.MockTransport(ok_handler))  # type: ignore[method-assign]

        res = client.dispatch_event(payload={"event_id": "e1"}, idempotency_key="idem-1")
        self.assertTrue(res.accepted)
        self.assertEqual(res.external_execution_id, "exec-123")
        self.assertEqual(captured["headers"]["x-automation-secret"], _TEST_WEBHOOK_SECRET)
        self.assertEqual(captured["headers"]["x-idempotency-key"], "idem-1")
        ts = captured["headers"]["x-automation-timestamp"]
        expected_sig = sign_webhook_payload(_TEST_WEBHOOK_SECRET, ts, captured["body"])
        self.assertEqual(captured["headers"]["x-automation-signature"], expected_sig)

        # Transient timeout vs permanent auth error
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("read timeout", request=request)

        client._new_http_client = lambda: httpx.Client(transport=httpx.MockTransport(timeout_handler))  # type: ignore[method-assign]
        t_res = client.dispatch_event(payload={"event_id": "e1"}, idempotency_key="idem-1")
        self.assertFalse(t_res.accepted)
        self.assertTrue(t_res.retryable)
        self.assertEqual(t_res.error_code, "N8N_TIMEOUT_AMBIGUOUS")

        def auth_fail_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "Unauthorized"})

        client._new_http_client = lambda: httpx.Client(transport=httpx.MockTransport(auth_fail_handler))  # type: ignore[method-assign]
        a_res = client.dispatch_event(payload={"event_id": "e1"}, idempotency_key="idem-1")
        self.assertFalse(a_res.accepted)
        self.assertFalse(a_res.retryable)
        self.assertEqual(a_res.error_code, "N8N_AUTH_ERROR")

    def test_state_machine_rejects_invalid_transitions(self) -> None:
        validate_status_transition(AutomationEventStatus.PENDING, AutomationEventStatus.PROCESSING)
        validate_status_transition(AutomationEventStatus.PROCESSING, AutomationEventStatus.SUCCEEDED)
        with self.assertRaises(ValueError):
            validate_status_transition(
                AutomationEventStatus.SUCCEEDED, AutomationEventStatus.PROCESSING
            )
        with self.assertRaises(ValueError):
            validate_status_transition(
                AutomationEventStatus.CANCELLED, AutomationEventStatus.SUCCEEDED
            )


class TestAutomationPostgresAndAPI(unittest.TestCase):
    """Integration tests against `lead_management_test` with mocked n8n HTTP transport."""

    @classmethod
    def setUpClass(cls) -> None:
        settings = get_settings()
        alembic_cfg = Config("alembic.ini")
        alembic_cfg.set_main_option(
            "sqlalchemy.url", settings.TEST_DATABASE_URL.replace("%", "%%")
        )
        command.upgrade(alembic_cfg, "head")
        cls.test_engine = create_db_engine(settings.TEST_DATABASE_URL)
        cls.TestSessionLocal = sessionmaker(
            bind=cls.test_engine, autocommit=False, autoflush=False, expire_on_commit=False
        )

    @classmethod
    def tearDownClass(cls) -> None:
        app.dependency_overrides.clear()
        cls.test_engine.dispose()

    def setUp(self) -> None:
        with self.TestSessionLocal() as db:
            db.execute(text("DELETE FROM automation_events"))
            db.execute(text("DELETE FROM lead_scores"))
            db.execute(text("DELETE FROM lead_analyses"))
            db.execute(text("DELETE FROM leads"))
            db.commit()

        def override_get_db():
            db = self.TestSessionLocal()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        self.test_settings = Settings(
            _env_file=None,
            DATABASE_URL=get_settings().TEST_DATABASE_URL,
            TEST_DATABASE_URL=get_settings().TEST_DATABASE_URL,
            N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/project1-lead-automation",
            N8N_WEBHOOK_SECRET=_TEST_WEBHOOK_SECRET,
            N8N_CALLBACK_SECRET=_TEST_CALLBACK_SECRET,
            N8N_MAX_RETRY_ATTEMPTS=2,
            N8N_RETRY_BASE_DELAY_SECONDS=1,
            N8N_DRY_RUN_MODE=True,
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_session_factory] = lambda: self.TestSessionLocal
        app.dependency_overrides[get_settings] = lambda: self.test_settings

    def tearDown(self) -> None:
        app.dependency_overrides.pop(get_n8n_client, None)
        clear_correlation_context()

    def _seed_scored_lead(
        self,
        *,
        score: int = 97,
        classification: str = "HOT",
        requires_human_review: bool = False,
        automation_eligible: bool = True,
        lead_status: str = "new",
        budget: str | None = "$12,000 - $18,000 USD",
        timeline: str | None = "30 days",
        stale_score: bool = False,
        with_score: bool = True,
        with_analysis: bool = True,
    ) -> tuple[Lead, LeadAnalysis | None, LeadScore | None]:
        lead_id = uuid4()
        lead = Lead(
            id=lead_id,
            name="Private Name",
            email="private.email@example.com",
            company="VelocityOps",
            industry="Logistics Software",
            requirements="Automate AI lead qualification and HubSpot CRM routing.",
            budget=budget,
            timeline=timeline,
            status=lead_status,
            created_at=datetime.now(timezone.utc),
        )
        fp = compute_lead_fingerprint(
            LeadInferenceInput(
                company=lead.company,
                industry=lead.industry,
                requirements=lead.requirements,
                budget=lead.budget,
                timeline=lead.timeline,
            )
        )
        analysis: LeadAnalysis | None = None
        score_rec: LeadScore | None = None
        with self.TestSessionLocal() as db:
            db.add(lead)
            db.flush()
            if with_analysis:
                analysis = LeadAnalysis(
                    id=uuid4(),
                    lead_id=lead_id,
                    analysis={
                        "summary": "Summary",
                        "business_need": "Need",
                        "use_cases": [],
                        "buying_intent": "high",
                        "budget_min": 12000.0 if budget else None,
                        "budget_max": 18000.0 if budget else None,
                        "budget_currency": "USD" if budget else None,
                        "budget_clarity": "clear" if budget else "unknown",
                        "timeline_days": 30 if timeline else None,
                        "urgency": "high" if timeline else "unknown",
                        "requirements_clarity": "medium",
                        "missing_information": [],
                        "recommended_next_action": "Call",
                    },
                    requires_human_review=requires_human_review,
                    verification_notes=[],
                    model_name="qwen2.5:1.5b",
                    prompt_version="lead_qualification_v1.1",
                    input_fingerprint=fp,
                    created_at=datetime.now(timezone.utc),
                )
                db.add(analysis)
                db.flush()
                if with_score:
                    score_rec = LeadScore(
                        id=uuid4(),
                        lead_id=lead_id,
                        analysis_id=analysis.id,
                        score=score,
                        classification=classification,
                        score_breakdown={
                            "budget": 30 if score >= 75 else 14,
                            "timeline": 25 if score >= 75 else 13,
                            "requirements": 20,
                            "service_relevance": max(0, score - 85) if score >= 85 else 8,
                            "completeness": 10 if score >= 75 else max(0, score - 55),
                            "total": score,
                        }
                        if score in (97, 60)
                        else {
                            "budget": 0,
                            "timeline": 0,
                            "requirements": 9,
                            "service_relevance": 0,
                            "completeness": 6,
                            "total": 15,
                        },
                        qualification_reasons=["Deterministic rule summary."],
                        missing_information=[] if score >= 75 else ["budget"],
                        requires_human_review=requires_human_review,
                        automation_eligible=automation_eligible,
                        automation_block_reasons=[] if automation_eligible else ["Blocked"],
                        recommended_action="Deterministic action.",
                        scoring_version="lead_scoring_v1.0",
                        input_fingerprint=("stale_" + "0" * 58) if stale_score else fp,
                        created_at=datetime.now(timezone.utc),
                    )
                    db.add(score_rec)
            db.commit()
        return lead, analysis, score_rec

    def test_routing_branches_dry_run_pii_minimization_and_idempotency(self) -> None:
        # HOT -> priority_sales_alert / hot_lead_workflow
        hot_lead, _, _ = self._seed_scored_lead(score=97, classification="HOT")
        s1, d1 = _call_api("POST", f"/api/v1/leads/{hot_lead.id}/automation")
        self.assertEqual(s1, 201)
        self.assertEqual(d1["event_type"], AutomationEventType.PRIORITY_SALES_ALERT.value)
        self.assertEqual(d1["workflow_type"], AutomationWorkflowType.HOT_LEAD_WORKFLOW.value)
        self.assertEqual(d1["status"], AutomationEventStatus.PENDING.value)
        self.assertTrue(d1["dry_run"])
        self.assertFalse(d1["payload"]["contact_authorization"]["external_contact_permitted"])
        self.assertNotIn("Private Name", json.dumps(d1["payload"]))
        self.assertNotIn("private.email@example.com", json.dumps(d1["payload"]))

        # Duplicate POST returns 200 with exact same event ID and idempotency_key
        s_dup, d_dup = _call_api("POST", f"/api/v1/leads/{hot_lead.id}/automation")
        self.assertEqual(s_dup, 200)
        self.assertEqual(d_dup["id"], d1["id"])
        self.assertEqual(d_dup["idempotency_key"], d1["idempotency_key"])

        # WARM -> follow_up_plan / warm_lead_workflow
        warm_lead, _, _ = self._seed_scored_lead(score=60, classification="WARM")
        s_warm, d_warm = _call_api("POST", f"/api/v1/leads/{warm_lead.id}/automation")
        self.assertEqual(s_warm, 201)
        self.assertEqual(d_warm["event_type"], AutomationEventType.FOLLOW_UP_PLAN.value)
        self.assertEqual(d_warm["workflow_type"], AutomationWorkflowType.WARM_LEAD_WORKFLOW.value)

        # COLD -> low_priority_log / cold_lead_workflow
        cold_lead, _, _ = self._seed_scored_lead(
            score=15, classification="COLD", automation_eligible=False, budget=None, timeline=None
        )
        s_cold, d_cold = _call_api("POST", f"/api/v1/leads/{cold_lead.id}/automation")
        self.assertEqual(s_cold, 201)
        self.assertEqual(d_cold["event_type"], AutomationEventType.LOW_PRIORITY_LOG.value)
        self.assertEqual(d_cold["workflow_type"], AutomationWorkflowType.COLD_LEAD_WORKFLOW.value)

        # Human review -> human_review_alert / human_review_workflow (customer outreach blocked)
        rev_lead, _, _ = self._seed_scored_lead(
            score=15,
            classification="COLD",
            requires_human_review=True,
            automation_eligible=False,
            budget=None,
            timeline=None,
        )
        s_rev, d_rev = _call_api("POST", f"/api/v1/leads/{rev_lead.id}/automation")
        self.assertEqual(s_rev, 201)
        self.assertEqual(d_rev["event_type"], AutomationEventType.HUMAN_REVIEW_ALERT.value)
        self.assertEqual(
            d_rev["workflow_type"], AutomationWorkflowType.HUMAN_REVIEW_WORKFLOW.value
        )

        # History & event retrieval
        s_hist, hist = _call_api("GET", f"/api/v1/leads/{hot_lead.id}/automation")
        self.assertEqual(s_hist, 200)
        self.assertEqual(hist["total"], 1)
        s_ev, ev = _call_api("GET", f"/api/v1/automation/events/{d1['id']}")
        self.assertEqual(s_ev, 200)
        self.assertEqual(ev["id"], d1["id"])

    def test_prerequisites_and_ineligible_status_blocked(self) -> None:
        no_an, _, _ = self._seed_scored_lead(with_analysis=False, with_score=False)
        self.assertEqual(_call_api("POST", f"/api/v1/leads/{no_an.id}/automation")[0], 409)

        stale_sc, _, _ = self._seed_scored_lead(stale_score=True)
        self.assertEqual(_call_api("POST", f"/api/v1/leads/{stale_sc.id}/automation")[0], 409)

        conv_lead, _, _ = self._seed_scored_lead(lead_status="converted", automation_eligible=False)
        self.assertEqual(_call_api("POST", f"/api/v1/leads/{conv_lead.id}/automation")[0], 409)

    def test_concurrent_claims_and_interrupted_recovery(self) -> None:
        lead, _, _ = self._seed_scored_lead()
        _, d = _call_api("POST", f"/api/v1/leads/{lead.id}/automation")
        eid = uuid4() if False else d["id"]

        with self.TestSessionLocal() as db1, self.TestSessionLocal() as db2:
            c1 = claim_event_for_dispatch(db1, eid)
            c2 = claim_event_for_dispatch(db2, eid)
            self.assertIsNotNone(c1)
            self.assertIsNone(c2)  # Second concurrent dispatcher cannot claim same event

        # Simulate stranded PROCESSING event older than 300s
        with self.TestSessionLocal() as db:
            ev = db.get(AutomationEvent, eid)
            assert ev is not None
            ev.updated_at = datetime.now(timezone.utc) - timedelta(seconds=400)
            db.commit()
            recovered = recover_interrupted_events(db, stale_after_seconds=300)
            self.assertEqual(len(recovered), 1)
            db.refresh(ev)
            self.assertEqual(ev.status, AutomationEventStatus.PENDING.value)

    def test_auth_replay_protection_callbacks_and_staleness_invalidation(self) -> None:
        lead, _, _ = self._seed_scored_lead()
        _, created = _call_api("POST", f"/api/v1/leads/{lead.id}/automation")
        eid = created["id"]

        # Unauthorized & expired timestamp rejected (401)
        self.assertEqual(_call_api("POST", f"/api/v1/automation/events/{eid}/authorize")[0], 401)
        self.assertEqual(
            _call_api(
                "POST",
                f"/api/v1/automation/events/{eid}/authorize",
                headers=_auth_headers(secret="wrong_secret"),
            )[0],
            401,
        )
        self.assertEqual(
            _call_api(
                "POST",
                f"/api/v1/automation/events/{eid}/authorize",
                headers=_auth_headers(offset_sec=-900),
            )[0],
            401,
        )

        # Valid auth -> authorized=True
        s_auth, auth_body = _call_api(
            "POST", f"/api/v1/automation/events/{eid}/authorize", headers=_auth_headers()
        )
        self.assertEqual(s_auth, 200)
        self.assertTrue(auth_body["authorized"])

        # Dispatch with mocked n8n acceptance -> stays PROCESSING until callback
        mock_client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        mock_client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(
                lambda req: httpx.Response(202, json={"execution_id": "n8n-exec-1"})
            )
        )
        app.dependency_overrides[get_n8n_client] = lambda: mock_client
        s_disp, disp_body = _call_api(
            "POST", f"/api/v1/automation/events/{eid}/dispatch", headers=_auth_headers()
        )
        self.assertEqual(s_disp, 200)
        self.assertEqual(disp_body["status"], AutomationEventStatus.PROCESSING.value)
        self.assertEqual(disp_body["external_execution_id"], "n8n-exec-1")

        # Callback succeeded -> SUCCEEDED; duplicate callback stays SUCCEEDED cleanly
        cb_payload = {
            "status": "succeeded",
            "external_execution_id": "n8n-exec-1",
            "dry_run_preview": {"dry_run": True, "subject": "[DRY-RUN] Alert"},
        }
        s_cb, cb_body = _call_api(
            "POST",
            f"/api/v1/automation/events/{eid}/callback",
            json_body=cb_payload,
            headers=_auth_headers(),
        )
        self.assertEqual(s_cb, 200)
        self.assertEqual(cb_body["status"], AutomationEventStatus.SUCCEEDED.value)

        # Duplicate/regressing callback cannot revert SUCCEEDED
        s_cb2, cb_body2 = _call_api(
            "POST",
            f"/api/v1/automation/events/{eid}/callback",
            json_body={"status": "failed", "error_message": "late error"},
            headers=_auth_headers(),
        )
        self.assertEqual(s_cb2, 200)
        self.assertEqual(cb_body2["status"], AutomationEventStatus.SUCCEEDED.value)

        # Lead edited after a NEW pending event is created -> authorize blocks it!
        lead2, _, _ = self._seed_scored_lead()
        _, ev2 = _call_api("POST", f"/api/v1/leads/{lead2.id}/automation")
        _call_api("PATCH", f"/api/v1/leads/{lead2.id}", json_body={"budget": "USD 30000"})
        s_auth2, auth2 = _call_api(
            "POST", f"/api/v1/automation/events/{ev2['id']}/authorize", headers=_auth_headers()
        )
        self.assertEqual(s_auth2, 200)
        self.assertFalse(auth2["authorized"])
        self.assertEqual(auth2["event_status"], AutomationEventStatus.BLOCKED.value)

    def test_retry_limits_transient_and_permanent_failures(self) -> None:
        lead, _, _ = self._seed_scored_lead()
        _, ev = _call_api("POST", f"/api/v1/leads/{lead.id}/automation")
        eid = ev["id"]

        # 1st attempt: transient 503 -> back to PENDING with next_retry_at
        transient_client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        transient_client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(lambda req: httpx.Response(503))
        )
        res1 = dispatch_automation_event(
            eid,
            session_factory=self.TestSessionLocal,
            n8n_client=transient_client,
            settings=self.test_settings,
        )
        assert res1 is not None
        self.assertEqual(res1.status, AutomationEventStatus.PENDING.value)
        self.assertEqual(res1.attempt_count, 1)
        self.assertIsNotNone(res1.next_retry_at)

        # Clear next_retry_at to simulate backoff elapsed; 2nd attempt hits max_attempts=2 -> FAILED
        with self.TestSessionLocal() as db:
            row = db.get(AutomationEvent, eid)
            assert row is not None
            row.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        res2 = dispatch_automation_event(
            eid,
            session_factory=self.TestSessionLocal,
            n8n_client=transient_client,
            settings=self.test_settings,
        )
        assert res2 is not None
        self.assertEqual(res2.status, AutomationEventStatus.FAILED.value)
        self.assertEqual(res2.attempt_count, 2)
        self.assertIsNone(res2.next_retry_at)

        # Permanent 401 failure stops immediately on attempt 1
        lead2, _, _ = self._seed_scored_lead()
        _, ev2 = _call_api("POST", f"/api/v1/leads/{lead2.id}/automation")
        perm_client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        perm_client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(lambda req: httpx.Response(401))
        )
        res_perm = dispatch_automation_event(
            ev2["id"],
            session_factory=self.TestSessionLocal,
            n8n_client=perm_client,
            settings=self.test_settings,
        )
        assert res_perm is not None
        self.assertEqual(res_perm.status, AutomationEventStatus.FAILED.value)
        self.assertEqual(res_perm.attempt_count, 1)
        self.assertEqual(res_perm.last_error_code, "N8N_AUTH_ERROR")

    def test_openapi_documents_automation_endpoints(self) -> None:
        code, schema = _call_api("GET", "/openapi.json")
        self.assertEqual(code, 200)
        paths = schema["paths"]
        self.assertIn("/api/v1/leads/{lead_id}/automation", paths)
        self.assertIn("/api/v1/automation/events/{event_id}", paths)
        self.assertIn("/api/v1/automation/events/{event_id}/authorize", paths)
        self.assertIn("/api/v1/automation/events/{event_id}/callback", paths)
        self.assertIn("/api/v1/automation/events/{event_id}/dispatch", paths)
        self.assertIn("/api/v1/automation/dispatch-pending", paths)


if __name__ == "__main__":
    unittest.main()
