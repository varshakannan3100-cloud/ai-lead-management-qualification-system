"""Comprehensive Step 10 tests: concurrency, permanent failures, boundaries, security, and readiness."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
import anyio
import httpx
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import clear_correlation_context
from app.core.prompts.lead_qualification import LeadInferenceInput, compute_lead_fingerprint
from app.db.models.automation_event import AutomationEvent
from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis
from app.db.models.lead_score import LeadScore
from app.db.session import create_db_engine, get_db, get_session_factory
from app.main import app, create_app
from app.schemas.automation import (
    AutomationCallbackRequest,
    AutomationEventStatus,
)
from app.schemas.qualification import LeadAIAnalysis, VerifiedLeadFacts
from app.services.automation_service import (
    AutomationStateError,
    authorize_event_execution,
    claim_event_for_dispatch,
    dispatch_automation_event,
    handle_execution_callback,
    recover_interrupted_events,
)
from app.services.n8n_client import N8nConfigurationError, N8nWebhookClient, get_n8n_client
from app.services.ollama_client import (
    OllamaClient,
    OllamaInvalidResponseError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    get_ollama_client,
)
from app.services.readiness_service import check_n8n_readiness, check_ollama_readiness
from app.services.scoring_engine import (
    AnalysisScoringContext,
    LeadScoringInput,
    calculate_lead_score,
)

_TEST_CALLBACK_SECRET = "test_only_callback_secret_not_real"
_TEST_WEBHOOK_SECRET = "test_only_webhook_secret_not_real"


async def _asgi_req(
    target_app,
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict]:
    if raw_body is not None:
        payload_bytes = raw_body
    elif json_body is not None:
        payload_bytes = json.dumps(json_body).encode("utf-8")
    else:
        payload_bytes = b""

    req_headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
    if json_body is not None or raw_body is not None:
        req_headers.append((b"content-type", b"application/json"))
    for k, v in (headers or {}).items():
        req_headers.append((k.lower().encode("ascii"), v.encode("latin-1")))

    req_path, _, query_str = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": req_path,
        "raw_path": req_path.encode("ascii"),
        "query_string": query_str.encode("ascii"),
        "headers": req_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent: list[dict] = []
    sent_flag = False

    async def receive() -> dict:
        nonlocal sent_flag
        if not sent_flag:
            sent_flag = True
            return {"type": "http.request", "body": payload_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg: dict) -> None:
        sent.append(msg)

    await target_app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    resp_headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in start.get("headers", [])
    }
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], resp_headers, json.loads(body)


def _auth_headers(secret: str = _TEST_CALLBACK_SECRET, offset_sec: int = 0) -> dict[str, str]:
    return {
        "X-Automation-Secret": secret,
        "X-Automation-Timestamp": str(int(time.time()) + offset_sec),
    }


class TestUnitReliabilityAndBoundaries(unittest.TestCase):
    """Pure unit tests for scoring boundaries, Ollama/n8n edges, and readiness HTTPX probes."""

    def test_scoring_budget_midpoint_and_timeline_boundaries(self) -> None:
        def _score_pair(budget: str | None, timeline: str | None) -> tuple[int, int]:
            from app.services.deterministic_extractor import extract_deterministic_facts

            facts = extract_deterministic_facts(
                company="ScaleCorp",
                industry="SaaS",
                budget=budget,
                timeline=timeline,
            )
            lead = LeadScoringInput(
                name="Alex",
                email="alex@scalecorp.example",
                company="ScaleCorp",
                industry="SaaS",
                requirements="Automate inbound lead triage workflow for 200 monthly leads.",
                budget=budget,
                timeline=timeline,
                status="new",
                input_fingerprint="f" * 64,
            )
            ctx = AnalysisScoringContext(
                prompt_version="lead_qualification_v1.1",
                input_fingerprint="f" * 64,
                requires_human_review=False,
            )
            res = calculate_lead_score(lead=lead, facts=facts, analysis=ctx)
            return res.score_breakdown.budget, res.score_breakdown.timeline

        # Midpoint of $8,000 - $12,000 USD is 10,000 USD -> high tier (30 pts)
        self.assertEqual(_score_pair("USD 8000 - 12000", "30 days"), (30, 25))
        # Timeline tiers: <=30 (25), <=60 (19), <=90 (13), <=180 (8), <=3650 (4), missing (0)
        self.assertEqual(_score_pair("USD 5000", "31 days"), (22, 19))
        self.assertEqual(_score_pair("USD 5000", "60 days"), (22, 19))
        self.assertEqual(_score_pair("USD 5000", "90 days"), (22, 13))
        self.assertEqual(_score_pair("USD 5000", "91 days"), (22, 8))
        self.assertEqual(_score_pair("USD 5000", "180 days"), (22, 8))
        self.assertEqual(_score_pair("USD 5000", "365 days"), (22, 4))
        self.assertEqual(_score_pair("USD 5000", None), (22, 0))

    def test_ollama_client_model_listing_and_http_error_edges(self) -> None:
        client = OllamaClient(base_url="http://127.0.0.1:11434", model="qwen2.5:1.5b", max_parse_retries=0)

        # is_model_available with :latest fallback
        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
            ),
        )
        self.assertTrue(client.is_model_available())

        # is_model_available invalid JSON -> OllamaInvalidResponseError
        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="bad-json")),
        )
        with self.assertRaises(OllamaInvalidResponseError):
            client.is_model_available()

        # is_model_available ConnectError & TimeoutException
        def _conn_err(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=req)

        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_conn_err),
        )
        with self.assertRaises(OllamaUnavailableError):
            client.is_model_available()

        def _timeout_err(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=req)

        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_timeout_err),
        )
        with self.assertRaises(OllamaTimeoutError):
            client.is_model_available()

        # generate_structured_analysis: 404 model not found, 500 server error, non-str content
        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(lambda _r: httpx.Response(404)),
        )
        with self.assertRaises(OllamaModelNotFoundError):
            client.generate_structured_analysis(
                system_prompt="s", user_prompt="u", response_model=LeadAIAnalysis
            )

        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
        )
        with self.assertRaises(OllamaInvalidResponseError):
            client.generate_structured_analysis(
                system_prompt="s", user_prompt="u", response_model=LeadAIAnalysis
            )

        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"message": {"content": 123}})
            ),
        )
        with self.assertRaises(OllamaInvalidResponseError):
            client.generate_structured_analysis(
                system_prompt="s", user_prompt="u", response_model=LeadAIAnalysis
            )

    def test_n8n_client_configuration_and_status_classification(self) -> None:
        with self.assertRaises(N8nConfigurationError):
            N8nWebhookClient(webhook_url=None, webhook_secret="s").dispatch_event(
                payload={}, idempotency_key="k"
            )
        with self.assertRaises(N8nConfigurationError):
            N8nWebhookClient(webhook_url="http://127.0.0.1:5678/wh", webhook_secret=None).dispatch_event(
                payload={}, idempotency_key="k"
            )

        client = N8nWebhookClient(webhook_url="http://127.0.0.1:5678/wh", webhook_secret="s")
        # Transport error -> retryable
        def _proto_err(req: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("reset", request=req)

        client._new_http_client = lambda: httpx.Client(transport=httpx.MockTransport(_proto_err))  # type: ignore[method-assign]
        res_proto = client.dispatch_event(payload={"a": 1}, idempotency_key="k1")
        self.assertTrue(res_proto.retryable)
        self.assertEqual(res_proto.error_code, "N8N_HTTP_TRANSPORT_ERROR")

        # 400 Bad Request -> non-retryable permanent error
        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(lambda _r: httpx.Response(400))
        )
        res_400 = client.dispatch_event(payload={"a": 1}, idempotency_key="k2")
        self.assertFalse(res_400.retryable)
        self.assertEqual(res_400.error_code, "N8N_PERMANENT_CLIENT_ERROR")

        # 502 Bad Gateway -> retryable
        client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(lambda _r: httpx.Response(502))
        )
        res_502 = client.dispatch_event(payload={"a": 1}, idempotency_key="k3")
        self.assertTrue(res_502.retryable)
        self.assertEqual(res_502.error_code, "N8N_TRANSIENT_SERVER_ERROR")

    def test_readiness_probes_exercise_real_httpx_outcomes(self) -> None:
        settings = Settings(
            _env_file=None,
            OLLAMA_BASE_URL="http://127.0.0.1:11434",
            OLLAMA_MODEL="qwen2.5:1.5b",
            N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/project1-lead-automation",
        )

        # Unconfigured n8n -> unconfigured
        unconf = Settings(_env_file=None, N8N_WEBHOOK_URL=None)
        self.assertEqual(check_n8n_readiness(unconf).status, "unconfigured")

        # Mock httpx.Client cleanly (keep reference to real httpx.Client to avoid recursion)
        real_httpx_client = httpx.Client
        with patch(
            "app.services.readiness_service.httpx.Client",
            side_effect=lambda **kw: real_httpx_client(
                base_url=kw["base_url"],
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
                    if req.url.path == "/api/tags"
                    else httpx.Response(200, json={"status": "ok"})
                ),
            ),
        ):
            ol_ok = check_ollama_readiness(settings)
            n8n_ok = check_n8n_readiness(settings)
            self.assertEqual(ol_ok.status, "up")
            self.assertIn("available", ol_ok.detail or "")
            self.assertEqual(n8n_ok.status, "up")

        with patch(
            "app.services.readiness_service.httpx.Client",
            side_effect=lambda **kw: real_httpx_client(
                base_url=kw["base_url"],
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, json={"models": []})
                    if req.url.path == "/api/tags"
                    else httpx.Response(503)
                ),
            ),
        ):
            ol_missing_tag = check_ollama_readiness(settings)
            n8n_503 = check_n8n_readiness(settings)
            self.assertEqual(ol_missing_tag.status, "up")
            self.assertIn("not listed", ol_missing_tag.detail or "")
            self.assertEqual(n8n_503.status, "unavailable")


class TestIntegrationConcurrencySecurityAndReliability(unittest.TestCase):
    """Integration suite on isolated `lead_management_test` PostgreSQL DB."""

    @classmethod
    def setUpClass(cls) -> None:
        settings = get_settings()
        if not settings.TEST_DATABASE_URL or settings.TEST_DATABASE_URL == settings.DATABASE_URL:
            raise RuntimeError("TEST_DATABASE_URL must be isolated from DATABASE_URL.")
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
            db.execute(text("TRUNCATE TABLE automation_events, lead_scores, lead_analyses, leads CASCADE"))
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
            N8N_MAX_RETRY_ATTEMPTS=3,
            N8N_RETRY_BASE_DELAY_SECONDS=1,
            N8N_DRY_RUN_MODE=True,
            AUTOMATION_REPLAY_WINDOW_SECONDS=300,
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_session_factory] = lambda: self.TestSessionLocal
        app.dependency_overrides[get_settings] = lambda: self.test_settings

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        clear_correlation_context()

    def _seed_hot_lead(self) -> tuple[Lead, LeadAnalysis, LeadScore]:
        lead_id = uuid4()
        lead = Lead(
            id=lead_id,
            name="Concurrency Lead",
            email="conc.lead@example.com",
            company="ReliabOps",
            industry="SaaS",
            requirements="Automate AI qualification pipeline for 500 monthly leads.",
            budget="$15,000 USD",
            timeline="30 days",
            status="new",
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
        with self.TestSessionLocal() as db:
            db.add(lead)
            db.flush()
            analysis = LeadAnalysis(
                id=uuid4(),
                lead_id=lead_id,
                analysis={
                    "summary": "High intent automation lead.",
                    "business_need": "Automated lead routing.",
                    "use_cases": ["Workflow Automation"],
                    "buying_intent": "high",
                    "budget_min": 15000.0,
                    "budget_max": 15000.0,
                    "budget_currency": "USD",
                    "budget_clarity": "clear",
                    "timeline_days": 30,
                    "urgency": "high",
                    "requirements_clarity": "high",
                    "missing_information": [],
                    "recommended_next_action": "Schedule call.",
                },
                requires_human_review=False,
                verification_notes=[],
                model_name="qwen2.5:1.5b",
                prompt_version="lead_qualification_v1.1",
                input_fingerprint=fp,
                created_at=datetime.now(timezone.utc),
            )
            db.add(analysis)
            db.flush()
            score = LeadScore(
                id=uuid4(),
                lead_id=lead_id,
                analysis_id=analysis.id,
                score=95,
                classification="HOT",
                score_breakdown={
                    "budget": 30,
                    "timeline": 25,
                    "requirements": 20,
                    "service_relevance": 10,
                    "completeness": 10,
                    "total": 95,
                },
                qualification_reasons=["Verified high budget and 30d timeline."],
                missing_information=[],
                requires_human_review=False,
                automation_eligible=True,
                automation_block_reasons=[],
                recommended_action="Immediate outreach.",
                scoring_version="lead_scoring_v1.0",
                input_fingerprint=fp,
                created_at=datetime.now(timezone.utc),
            )
            db.add(score)
            db.commit()
        return lead, analysis, score

    def test_concurrent_duplicate_authorize_allows_only_one_winner_per_attempt(self) -> None:
        lead, _, _ = self._seed_hot_lead()
        st, _, ev = anyio.run(
            lambda: _asgi_req(app, "POST", f"/api/v1/leads/{lead.id}/automation")
        )
        self.assertEqual(st, 201)
        eid = ev["id"]

        # Move to PROCESSING (attempt_count=1) cleanly via atomic claim
        with self.TestSessionLocal() as db:
            claimed = claim_event_for_dispatch(db, eid)
            self.assertIsNotNone(claimed)
            assert claimed is not None
            self.assertEqual(claimed.status, AutomationEventStatus.PROCESSING.value)
            self.assertEqual(claimed.attempt_count, 1)

        # Launch 4 genuine concurrent threads with separate PostgreSQL sessions calling authorize
        barrier = threading.Barrier(4)

        def _worker() -> tuple[bool, str]:
            with self.TestSessionLocal() as session:
                barrier.wait(timeout=5.0)
                decision = authorize_event_execution(
                    session, eid, settings=self.test_settings, claim_execution=True
                )
                assert decision is not None
                return decision.authorized, decision.event_status.value

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: _worker(), range(4)))

        winners = [o for o in outcomes if o[0] is True]
        denials = [o for o in outcomes if o[0] is False]
        self.assertEqual(len(winners), 1, f"Expected exactly 1 winner, got {outcomes}")
        self.assertEqual(len(denials), 3)
        # Active execution must remain in PROCESSING (not prematurely flipped to BLOCKED)
        for _, status_val in outcomes:
            self.assertEqual(status_val, AutomationEventStatus.PROCESSING.value)

        # Winner's callback succeeds cleanly
        s_cb, _, b_cb = anyio.run(
            lambda: _asgi_req(
                app,
                "POST",
                f"/api/v1/automation/events/{eid}/callback",
                json_body={"status": "succeeded", "external_execution_id": "n8n-win-1"},
                headers=_auth_headers(),
            )
        )
        self.assertEqual(s_cb, 200)
        self.assertEqual(b_cb["status"], AutomationEventStatus.SUCCEEDED.value)

    def test_concurrent_dispatches_and_max_retries_permanent_failure(self) -> None:
        lead, _, _ = self._seed_hot_lead()
        st, _, ev = anyio.run(
            lambda: _asgi_req(app, "POST", f"/api/v1/leads/{lead.id}/automation")
        )
        self.assertEqual(st, 201)
        eid = ev["id"]

        # Exhaust all 3 configured attempts with transient 503 failures
        transient = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        transient._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(lambda _r: httpx.Response(503))
        )

        for expected_attempt in (1, 2):
            res = dispatch_automation_event(
                eid,
                session_factory=self.TestSessionLocal,
                n8n_client=transient,
                settings=self.test_settings,
            )
            assert res is not None
            self.assertEqual(res.status, AutomationEventStatus.PENDING.value)
            self.assertEqual(res.attempt_count, expected_attempt)
            self.assertIsNotNone(res.next_retry_at)
            with self.TestSessionLocal() as db:
                row = db.get(AutomationEvent, eid)
                assert row is not None
                row.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                db.commit()

        # 3rd attempt hits max_attempts=3 -> permanently FAILED, next_retry_at=None
        res_final = dispatch_automation_event(
            eid,
            session_factory=self.TestSessionLocal,
            n8n_client=transient,
            settings=self.test_settings,
        )
        assert res_final is not None
        self.assertEqual(res_final.status, AutomationEventStatus.FAILED.value)
        self.assertEqual(res_final.attempt_count, 3)
        self.assertEqual(res_final.last_error_code, "N8N_TRANSIENT_SERVER_ERROR")
        self.assertIsNone(res_final.next_retry_at)

        # Permanently failed event cannot be claimed again or resurrected by late callback
        with self.TestSessionLocal() as db:
            self.assertIsNone(claim_event_for_dispatch(db, eid))
        s_late, _, b_late = anyio.run(
            lambda: _asgi_req(
                app,
                "POST",
                f"/api/v1/automation/events/{eid}/callback",
                json_body={"status": "succeeded", "external_execution_id": "late-exec"},
                headers=_auth_headers(),
            )
        )
        self.assertEqual(s_late, 409)
        self.assertEqual(b_late["error"]["code"], "INVALID_AUTOMATION_STATE")

        # Also test dispatch-pending batch HTTP endpoint & interrupted max-attempts recovery
        lead2, _, _ = self._seed_hot_lead()
        _, _, ev2 = anyio.run(
            lambda: _asgi_req(app, "POST", f"/api/v1/leads/{lead2.id}/automation")
        )
        ok_client = N8nWebhookClient(
            webhook_url="http://127.0.0.1:5678/webhook/test",
            webhook_secret=_TEST_WEBHOOK_SECRET,
        )
        ok_client._new_http_client = lambda: httpx.Client(  # type: ignore[method-assign]
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(202, json={"execution_id": "batch-1"})
            )
        )
        app.dependency_overrides[get_n8n_client] = lambda: ok_client
        s_batch, _, b_batch = anyio.run(
            lambda: _asgi_req(app, "POST", "/api/v1/automation/dispatch-pending", headers=_auth_headers())
        )
        self.assertEqual(s_batch, 200)
        self.assertEqual(b_batch["dispatched"], 1)

        # Mismatched execution ID callback on PROCESSING event -> 409
        with self.TestSessionLocal() as db:
            with self.assertRaises(AutomationStateError):
                handle_execution_callback(
                    db,
                    ev2["id"],
                    AutomationCallbackRequest(
                        status=AutomationEventStatus.SUCCEEDED,
                        external_execution_id="wrong-old-exec",
                    ),
                )

        # Interrupted recovery at max_attempts -> FAILED (INTERRUPTED_MAX_ATTEMPTS)
        with self.TestSessionLocal() as db:
            row2 = db.get(AutomationEvent, ev2["id"])
            assert row2 is not None
            row2.attempt_count = row2.max_attempts
            row2.updated_at = datetime.now(timezone.utc) - timedelta(seconds=600)
            db.commit()
            recovered = recover_interrupted_events(db, stale_after_seconds=300)
            self.assertEqual(len(recovered), 1)
            db.refresh(row2)
            self.assertEqual(row2.status, AutomationEventStatus.FAILED.value)
            self.assertEqual(row2.last_error_code, "INTERRUPTED_MAX_ATTEMPTS")

    def test_security_boundaries_unicode_max_lengths_and_error_handlers(self) -> None:
        # 1. Unicode & max-length (2000) lead creation
        s_ok, _, d_ok = anyio.run(
            lambda: _asgi_req(
                app,
                "POST",
                "/api/v1/leads",
                json_body={
                    "name": "Renée Müller",
                    "email": "renee.muller@cafe-tokyo.example",
                    "company": "Café 東京 Automation Co.",
                    "requirements": "A" * 2000,
                },
            )
        )
        self.assertEqual(s_ok, 201)
        self.assertEqual(d_ok["name"], "Renée Müller")

        # 2. Overflow > 2000 requirements + immutable PATCH fields rejected (422)
        s_over, _, _ = anyio.run(
            lambda: _asgi_req(
                app,
                "POST",
                "/api/v1/leads",
                json_body={
                    "name": "Overflow",
                    "email": "overflow@example.com",
                    "company": "Co",
                    "requirements": "B" * 2001,
                },
            )
        )
        self.assertEqual(s_over, 422)

        s_imm, _, _ = anyio.run(
            lambda: _asgi_req(
                app,
                "PATCH",
                f"/api/v1/leads/{d_ok['id']}",
                json_body={"id": str(uuid4())},
            )
        )
        self.assertEqual(s_imm, 422)

        # 3. SQL injection-like search input safely returns 0 results without altering DB
        s_sqli, _, d_sqli = anyio.run(
            lambda: _asgi_req(
                app,
                "GET",
                "/api/v1/leads?search=%27%3B%20DROP%20TABLE%20leads%3B%20--",
            )
        )
        self.assertEqual(s_sqli, 200)
        self.assertEqual(d_sqli["total"], 0)

        # 4. Malformed JSON body -> 422 VALIDATION_ERROR; Method Not Allowed -> 405
        s_mal, _, b_mal = anyio.run(
            lambda: _asgi_req(app, "POST", "/api/v1/leads", raw_body=b"{broken-json")
        )
        self.assertEqual(s_mal, 422)
        self.assertEqual(b_mal["error"]["code"], "VALIDATION_ERROR")

        s_405, _, b_405 = anyio.run(lambda: _asgi_req(app, "DELETE", "/health"))
        self.assertEqual(s_405, 405)
        self.assertEqual(b_405["error"]["code"], "METHOD_NOT_ALLOWED")

        # 5. Auth timestamp boundaries: future timestamp outside window, malformed timestamp, missing header, unconfigured secret
        lead, _, _ = self._seed_hot_lead()
        _, _, ev = anyio.run(
            lambda: _asgi_req(app, "POST", f"/api/v1/leads/{lead.id}/automation")
        )
        eid = ev["id"]
        for bad_hdrs, expected_code in [
            ({"X-Automation-Secret": _TEST_CALLBACK_SECRET}, "AUTOMATION_TIMESTAMP_MISSING"),
            (
                {"X-Automation-Secret": _TEST_CALLBACK_SECRET, "X-Automation-Timestamp": "not-int"},
                "AUTOMATION_TIMESTAMP_MALFORMED",
            ),
            (_auth_headers(offset_sec=900), "AUTOMATION_TIMESTAMP_EXPIRED"),
        ]:
            sc, _, bd = anyio.run(
                lambda h=bad_hdrs: _asgi_req(
                    app, "POST", f"/api/v1/automation/events/{eid}/authorize", headers=h
                )
            )
            self.assertEqual(sc, 401)
            self.assertEqual(bd["error"]["code"], expected_code)

        no_secret_settings = Settings(_env_file=None, N8N_CALLBACK_SECRET=None)
        app.dependency_overrides[get_settings] = lambda: no_secret_settings
        s_503, _, b_503 = anyio.run(
            lambda: _asgi_req(
                app, "POST", f"/api/v1/automation/events/{eid}/authorize", headers=_auth_headers()
            )
        )
        self.assertEqual(s_503, 503)
        self.assertEqual(b_503["error"]["code"], "AUTOMATION_AUTH_UNCONFIGURED")

        # 6. Automation 404 & DB error paths across automation endpoints
        app.dependency_overrides[get_settings] = lambda: self.test_settings
        missing_uuid = uuid4()
        for method, path, hdrs, body in [
            ("GET", f"/api/v1/leads/{missing_uuid}/automation", None, None),
            ("GET", f"/api/v1/automation/events/{missing_uuid}", None, None),
            ("POST", f"/api/v1/automation/events/{missing_uuid}/authorize", _auth_headers(), None),
            (
                "POST",
                f"/api/v1/automation/events/{missing_uuid}/callback",
                _auth_headers(),
                {"status": "succeeded"},
            ),
            ("POST", f"/api/v1/automation/events/{missing_uuid}/dispatch", _auth_headers(), None),
        ]:
            s_nf, _, _ = anyio.run(
                lambda m=method, p=path, h=hdrs, b=body: _asgi_req(app, m, p, json_body=b, headers=h)
            )
            self.assertEqual(s_nf, 404)

        # DB failure on automation endpoints returns sanitized 500 DATABASE_ERROR
        broken_db = MagicMock()
        broken_db.get.side_effect = SQLAlchemyError("postgresql://u:secret@db/prod")
        broken_factory = MagicMock()
        broken_factory.return_value.__enter__.return_value = broken_db
        broken_factory.return_value.__exit__.return_value = False
        app.dependency_overrides[get_db] = lambda: broken_db
        app.dependency_overrides[get_session_factory] = lambda: broken_factory
        s_db500, _, b_db500 = anyio.run(
            lambda: _asgi_req(app, "GET", f"/api/v1/automation/events/{eid}")
        )
        self.assertEqual(s_db500, 500)
        self.assertEqual(b_db500["error"]["code"], "DATABASE_ERROR")
        self.assertNotIn("secret", json.dumps(b_db500))


if __name__ == "__main__":
    unittest.main()
