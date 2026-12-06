"""Transactional outbox orchestration, eligibility verification, and retry management."""

from datetime import datetime, timedelta, timezone
import hashlib
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import AutomationPrerequisiteError, AutomationStateError
from app.core.logging import bind_correlation_context, log_event
from app.core.prompts.lead_qualification import LeadInferenceInput, compute_lead_fingerprint
from app.core.scoring_policy import ScoringPolicy, get_scoring_policy
from app.db.models.automation_event import AutomationEvent
from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis
from app.db.models.lead_score import LeadScore
from app.schemas.automation import (
    AutomationAuthorizationResponse,
    AutomationCallbackRequest,
    AutomationEventResponse,
    AutomationEventStatus,
    AutomationEventType,
    AutomationWorkflowType,
    ContactAuthorizationStatus,
    DispatchPendingResponse,
    validate_status_transition,
)
from app.schemas.scoring import LeadClassification
from app.services.deterministic_extractor import extract_deterministic_facts
from app.services.n8n_client import N8nConfigurationError, N8nWebhookClient
from app.services.scoring_engine import (
    AnalysisScoringContext,
    LeadScoringInput,
    evaluate_automation_eligibility,
)


logger = logging.getLogger("app.services.automation")

__all__ = [
    "AutomationPrerequisiteError",
    "AutomationStateError",
    "authorize_event_execution",
    "claim_event_for_dispatch",
    "compute_idempotency_key",
    "create_automation_event",
    "dispatch_automation_event",
    "dispatch_pending_events",
    "evaluate_contact_authorization",
    "get_automation_event",
    "handle_execution_callback",
    "list_lead_automation_events",
    "recover_interrupted_events",
    "to_event_response",
]


def compute_idempotency_key(
    *,
    lead_id: UUID,
    score_id: UUID,
    event_type: AutomationEventType,
    input_fingerprint: str,
) -> str:
    """Generate a deterministic idempotency key for a specific lead/score/workflow event."""
    raw = f"{lead_id}:{score_id}:{event_type.value}:{input_fingerprint}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def evaluate_contact_authorization(
    *,
    settings: Settings,
    event_type: AutomationEventType,
) -> ContactAuthorizationStatus:
    """Evaluate external communication permission separately from scoring eligibility."""
    if event_type in {
        AutomationEventType.HUMAN_REVIEW_ALERT,
        AutomationEventType.PRIORITY_SALES_ALERT,
        AutomationEventType.LOW_PRIORITY_LOG,
    }:
        return ContactAuthorizationStatus(
            external_contact_permitted=False,
            allowed_channels=["internal_notification"],
            consent_status="internal_only",
            dry_run_only=settings.N8N_DRY_RUN_MODE,
            block_reason=(
                "Internal workflow event only; external customer contact is not permitted."
            ),
        )

    # FOLLOW_UP_PLAN: customer outreach stays blocked until explicit consent & non-dry-run
    return ContactAuthorizationStatus(
        external_contact_permitted=False,
        allowed_channels=["internal_notification"],
        consent_status="not_verified",
        dry_run_only=settings.N8N_DRY_RUN_MODE,
        block_reason=(
            "Customer outreach blocked: dry-run mode active and explicit contact "
            "consent has not been verified."
        ),
    )


def _build_dry_run_preview(
    *,
    event_type: AutomationEventType,
    workflow_type: AutomationWorkflowType,
    lead: Lead,
    score_record: LeadScore,
    dry_run: bool,
) -> dict[str, Any]:
    """Generate a deterministic dry-run notification preview without LLM text injection."""
    prefix = "[DRY-RUN] " if dry_run else ""
    if event_type == AutomationEventType.HUMAN_REVIEW_ALERT:
        return {
            "dry_run": dry_run,
            "channel": "internal_review_queue",
            "subject": f"{prefix}Human Review Required: {lead.company} (Score {score_record.score})",
            "summary": (
                f"Lead at {lead.company} was flagged for manual review before any outreach."
            ),
            "block_reasons": list(score_record.automation_block_reasons),
        }
    if event_type == AutomationEventType.PRIORITY_SALES_ALERT:
        return {
            "dry_run": dry_run,
            "channel": "internal_sales_alert",
            "subject": f"{prefix}HOT Lead Alert: {lead.company} ({score_record.score}/100)",
            "summary": score_record.recommended_action,
            "workflow": workflow_type.value,
        }
    if event_type == AutomationEventType.FOLLOW_UP_PLAN:
        missing = ", ".join(score_record.missing_information) or "none"
        return {
            "dry_run": dry_run,
            "channel": "internal_followup_plan",
            "subject": f"{prefix}WARM Lead Follow-Up Plan: {lead.company} ({score_record.score}/100)",
            "summary": f"Prepare follow-up to clarify missing info: {missing}.",
            "workflow": workflow_type.value,
        }
    return {
        "dry_run": dry_run,
        "channel": "internal_crm_log",
        "subject": f"{prefix}COLD Lead Recorded: {lead.company} ({score_record.score}/100)",
        "summary": "Low-priority outcome logged; no customer outreach triggered.",
        "workflow": workflow_type.value,
    }


def _select_routing(
    *,
    lead: Lead,
    score_record: LeadScore,
    live_eligible: bool,
    live_review: bool,
    live_blocks: list[str],
    policy: ScoringPolicy,
) -> tuple[AutomationEventType, AutomationWorkflowType]:
    """Select deterministic event and workflow types from score and safety checks."""
    if lead.status not in policy.automation_allowed_statuses:
        raise AutomationPrerequisiteError(
            f"Lead lifecycle status '{lead.status}' is not eligible for automation."
        )

    if live_review:
        return (
            AutomationEventType.HUMAN_REVIEW_ALERT,
            AutomationWorkflowType.HUMAN_REVIEW_WORKFLOW,
        )

    classification = LeadClassification(score_record.classification)
    if classification == LeadClassification.HOT:
        if not live_eligible:
            raise AutomationPrerequisiteError(
                "HOT lead failed automation eligibility checks: " + "; ".join(live_blocks)
            )
        return (
            AutomationEventType.PRIORITY_SALES_ALERT,
            AutomationWorkflowType.HOT_LEAD_WORKFLOW,
        )

    if classification == LeadClassification.WARM:
        if not live_eligible:
            raise AutomationPrerequisiteError(
                "WARM lead failed automation eligibility checks: " + "; ".join(live_blocks)
            )
        return (
            AutomationEventType.FOLLOW_UP_PLAN,
            AutomationWorkflowType.WARM_LEAD_WORKFLOW,
        )

    return (
        AutomationEventType.LOW_PRIORITY_LOG,
        AutomationWorkflowType.COLD_LEAD_WORKFLOW,
    )


def _current_lead_fingerprint(lead: Lead) -> str:
    """Compute SHA-256 fingerprint of a Lead's current business fields."""
    return compute_lead_fingerprint(
        LeadInferenceInput(
            company=lead.company,
            industry=lead.industry,
            requirements=lead.requirements,
            budget=lead.budget,
            timeline=lead.timeline,
        )
    )


def _evaluate_live_checks(
    *,
    lead: Lead,
    analysis: LeadAnalysis,
    score_record: LeadScore,
    policy: ScoringPolicy,
) -> tuple[bool, list[str], bool, bool]:
    """Re-evaluate staleness, human review, and automation eligibility from DB state."""
    current_fp = _current_lead_fingerprint(lead)
    is_stale = (
        analysis.input_fingerprint != current_fp
        or score_record.input_fingerprint != current_fp
        or score_record.analysis_id != analysis.id
        or score_record.scoring_version != policy.version
        or analysis.prompt_version not in policy.supported_prompt_versions
    )
    facts = extract_deterministic_facts(
        company=lead.company,
        industry=lead.industry,
        budget=lead.budget,
        timeline=lead.timeline,
    )
    lead_input = LeadScoringInput(
        name=lead.name,
        email=lead.email,
        company=lead.company,
        industry=lead.industry,
        requirements=lead.requirements,
        budget=lead.budget,
        timeline=lead.timeline,
        status=lead.status,
        input_fingerprint=current_fp,
    )
    analysis_ctx = AnalysisScoringContext(
        prompt_version=analysis.prompt_version,
        input_fingerprint=analysis.input_fingerprint,
        requires_human_review=analysis.requires_human_review,
    )
    eligible, blocks, review = evaluate_automation_eligibility(
        lead=lead_input,
        facts=facts,
        analysis=analysis_ctx,
        score=score_record.score,
        is_stale=is_stale,
        policy=policy,
    )
    return eligible, blocks, review, is_stale


def create_automation_event(
    db: Session,
    lead_id: UUID,
    *,
    policy: ScoringPolicy | None = None,
    settings: Settings | None = None,
) -> tuple[AutomationEvent, bool] | None:
    """Validate qualification/eligibility and persist an idempotent outbox event."""
    active_policy = policy or get_scoring_policy()
    active_settings = settings or get_settings()

    lead = db.get(Lead, lead_id)
    if lead is None:
        return None
    bind_correlation_context(lead_id=lead_id)

    latest_analysis = db.execute(
        select(LeadAnalysis)
        .where(LeadAnalysis.lead_id == lead_id)
        .order_by(LeadAnalysis.created_at.desc(), LeadAnalysis.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest_analysis is None:
        raise AutomationPrerequisiteError(
            "Lead has no AI analysis yet. Run qualification and scoring first."
        )
    bind_correlation_context(analysis_id=latest_analysis.id)

    latest_score = db.execute(
        select(LeadScore)
        .where(LeadScore.lead_id == lead_id)
        .order_by(LeadScore.created_at.desc(), LeadScore.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest_score is None:
        raise AutomationPrerequisiteError(
            "Lead has no qualification score yet. Run POST /api/v1/leads/{lead_id}/score first."
        )
    bind_correlation_context(score_id=latest_score.id)

    live_eligible, live_blocks, live_review, is_stale = _evaluate_live_checks(
        lead=lead,
        analysis=latest_analysis,
        score_record=latest_score,
        policy=active_policy,
    )
    if is_stale:
        raise AutomationPrerequisiteError(
            "Latest AI analysis or score is stale. Re-run qualification and scoring before automation."
        )

    event_type, workflow_type = _select_routing(
        lead=lead,
        score_record=latest_score,
        live_eligible=live_eligible,
        live_review=live_review,
        live_blocks=live_blocks,
        policy=active_policy,
    )

    current_fp = _current_lead_fingerprint(lead)
    idempotency_key = compute_idempotency_key(
        lead_id=lead.id,
        score_id=latest_score.id,
        event_type=event_type,
        input_fingerprint=current_fp,
    )

    existing = db.execute(
        select(AutomationEvent).where(AutomationEvent.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None and existing.status != AutomationEventStatus.CANCELLED.value:
        bind_correlation_context(automation_event_id=existing.id)
        log_event(
            logger,
            logging.INFO,
            "automation.event.deduplicated",
            "Returned existing automation outbox event via idempotency key.",
            lead_id=lead.id,
            analysis_id=latest_analysis.id,
            score_id=latest_score.id,
            automation_event_id=existing.id,
            extra_fields={"workflow_type": existing.workflow_type, "status": existing.status},
        )
        return existing, False

    contact_auth = evaluate_contact_authorization(
        settings=active_settings,
        event_type=event_type,
    )
    preview = _build_dry_run_preview(
        event_type=event_type,
        workflow_type=workflow_type,
        lead=lead,
        score_record=latest_score,
        dry_run=active_settings.N8N_DRY_RUN_MODE,
    )

    event_id = uuid4()
    # Minimize PII in webhook payload (omit lead name and email)
    payload: dict[str, Any] = {
        "event_id": str(event_id),
        "lead_id": str(lead.id),
        "analysis_id": str(latest_analysis.id),
        "score_id": str(latest_score.id),
        "event_type": event_type.value,
        "workflow_type": workflow_type.value,
        "idempotency_key": idempotency_key,
        "input_fingerprint": current_fp,
        "company": lead.company,
        "industry": lead.industry,
        "lead_status": lead.status,
        "score": latest_score.score,
        "classification": latest_score.classification,
        "score_breakdown": latest_score.score_breakdown,
        "qualification_reasons": latest_score.qualification_reasons,
        "missing_information": latest_score.missing_information,
        "requires_human_review": live_review,
        "recommended_action": latest_score.recommended_action,
        "dry_run": active_settings.N8N_DRY_RUN_MODE,
        "contact_authorization": contact_auth.model_dump(mode="json"),
        "notification_preview": preview,
    }

    record = AutomationEvent(
        id=event_id,
        lead_id=lead.id,
        analysis_id=latest_analysis.id,
        score_id=latest_score.id,
        event_type=event_type.value,
        workflow_type=workflow_type.value,
        status=AutomationEventStatus.PENDING.value,
        idempotency_key=idempotency_key,
        input_fingerprint=current_fp,
        payload=payload,
        dry_run=active_settings.N8N_DRY_RUN_MODE,
        attempt_count=0,
        max_attempts=active_settings.N8N_MAX_RETRY_ATTEMPTS,
        dry_run_preview=preview,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        race_existing = db.execute(
            select(AutomationEvent).where(AutomationEvent.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if race_existing is not None:
            return race_existing, False
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    db.refresh(record)
    bind_correlation_context(automation_event_id=record.id)
    log_event(
        logger,
        logging.INFO,
        "automation.event.created",
        "Persisted automation outbox event.",
        lead_id=record.lead_id,
        analysis_id=record.analysis_id,
        score_id=record.score_id,
        automation_event_id=record.id,
        extra_fields={
            "event_type": record.event_type,
            "workflow_type": record.workflow_type,
            "dry_run": record.dry_run,
        },
    )
    return record, True


def authorize_event_execution(
    db: Session,
    event_id: UUID,
    *,
    policy: ScoringPolicy | None = None,
    settings: Settings | None = None,
    claim_execution: bool = True,
) -> AutomationAuthorizationResponse | None:
    """Re-verify safety, freshness, and eligibility immediately before execution.

    Acquires a PostgreSQL row lock (`FOR UPDATE`) so concurrent authorization
    checks serialize cleanly. When `claim_execution=True` on an active
    `processing` attempt, at most one caller per `attempt_count` may receive
    `authorized=True`.
    """
    active_policy = policy or get_scoring_policy()
    active_settings = settings or get_settings()

    event = db.execute(
        select(AutomationEvent)
        .where(AutomationEvent.id == event_id)
        .with_for_update()
    ).scalar_one_or_none()
    if event is None:
        return None
    event_lead_id = event.lead_id
    event_analysis_id = event.analysis_id
    event_score_id = event.score_id
    event_attempt_count = event.attempt_count
    event_dry_run = event.dry_run
    bind_correlation_context(
        lead_id=event_lead_id,
        analysis_id=event_analysis_id,
        score_id=event_score_id,
        automation_event_id=event.id,
    )

    event_type = AutomationEventType(event.event_type)
    workflow_type = AutomationWorkflowType(event.workflow_type)
    contact_auth = evaluate_contact_authorization(settings=active_settings, event_type=event_type)

    current_status = AutomationEventStatus(event.status)
    block_reasons: list[str] = []

    if current_status in {
        AutomationEventStatus.SUCCEEDED,
        AutomationEventStatus.BLOCKED,
        AutomationEventStatus.CANCELLED,
        AutomationEventStatus.FAILED,
    }:
        block_reasons.append(f"Event is in non-executable status '{current_status.value}'.")

    duplicate_processing_claim = False
    if (
        claim_execution
        and current_status == AutomationEventStatus.PROCESSING
        and event.attempt_count > 0
        and isinstance(event.payload, dict)
        and event.payload.get("_authorized_attempt") == event.attempt_count
    ):
        duplicate_processing_claim = True
        block_reasons.append("Execution attempt already authorized.")

    lead = db.get(Lead, event.lead_id)
    analysis = db.get(LeadAnalysis, event.analysis_id)
    score_record = db.get(LeadScore, event.score_id)
    latest_analysis = db.execute(
        select(LeadAnalysis)
        .where(LeadAnalysis.lead_id == event.lead_id)
        .order_by(LeadAnalysis.created_at.desc(), LeadAnalysis.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    latest_score = db.execute(
        select(LeadScore)
        .where(LeadScore.lead_id == event.lead_id)
        .order_by(LeadScore.created_at.desc(), LeadScore.id.desc())
        .limit(1)
    ).scalar_one_or_none()

    if lead is None or analysis is None or score_record is None:
        block_reasons.append("Referenced lead, analysis, or score no longer exists.")
    else:
        current_fp = _current_lead_fingerprint(lead)
        if event.input_fingerprint != current_fp:
            block_reasons.append("Lead data changed after automation event was created.")
        if latest_analysis is None or latest_analysis.id != analysis.id:
            block_reasons.append("A newer AI analysis supersedes the event snapshot.")
        if latest_score is None or latest_score.id != score_record.id:
            block_reasons.append("A newer qualification score supersedes the event snapshot.")

        live_eligible, live_blocks, live_review, is_stale = _evaluate_live_checks(
            lead=lead,
            analysis=analysis,
            score_record=score_record,
            policy=active_policy,
        )
        if is_stale:
            block_reasons.append("Referenced qualification data is stale.")
        if lead.status not in active_policy.automation_allowed_statuses:
            block_reasons.append(
                f"Lead lifecycle status '{lead.status}' no longer permits automation."
            )

        if event_type == AutomationEventType.HUMAN_REVIEW_ALERT:
            if not live_review:
                block_reasons.append("Human review condition no longer applies.")
        elif event_type in {
            AutomationEventType.PRIORITY_SALES_ALERT,
            AutomationEventType.FOLLOW_UP_PLAN,
        }:
            if live_review:
                block_reasons.append("Customer-facing workflow blocked: human review required.")
            if not live_eligible:
                block_reasons.extend(live_blocks)
        elif event_type == AutomationEventType.LOW_PRIORITY_LOG and live_review:
            block_reasons.append("Lead flagged for human review; route to review workflow instead.")

    # Deduplicate block reasons while preserving order
    deduped_blocks = list(dict.fromkeys(block_reasons))
    authorized = len(deduped_blocks) == 0

    if (
        authorized
        and claim_execution
        and current_status == AutomationEventStatus.PROCESSING
        and event.attempt_count > 0
    ):
        updated_payload = dict(event.payload or {})
        updated_payload["_authorized_attempt"] = event.attempt_count
        event.payload = updated_payload
        event.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(event)

    if (
        not authorized
        and not duplicate_processing_claim
        and current_status
        in {
            AutomationEventStatus.PENDING,
            AutomationEventStatus.PROCESSING,
        }
    ):
        event.status = AutomationEventStatus.BLOCKED.value
        event.last_error_code = "AUTHORIZATION_BLOCKED"
        event.last_error_message = "; ".join(deduped_blocks)[:500]
        event.updated_at = datetime.now(timezone.utc)
        event.completed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(event)
        current_status = AutomationEventStatus.BLOCKED
    elif duplicate_processing_claim:
        # Release row lock cleanly without blocking the legitimate active execution.
        db.rollback()

    if not authorized:
        log_event(
            logger,
            logging.WARNING,
            "automation.authorization.duplicate_denied"
            if duplicate_processing_claim
            else "automation.authorization.denied",
            "Duplicate concurrent authorization denied for active execution attempt."
            if duplicate_processing_claim
            else "Automation event blocked by pre-execution authorization checks.",
            lead_id=event_lead_id,
            analysis_id=event_analysis_id,
            score_id=event_score_id,
            automation_event_id=event_id,
            attempt_number=event_attempt_count,
            error_code=(
                "DUPLICATE_AUTHORIZATION_DENIED"
                if duplicate_processing_claim
                else "AUTHORIZATION_BLOCKED"
            ),
            extra_fields={"block_count": len(deduped_blocks)},
        )

    return AutomationAuthorizationResponse(
        event_id=event_id,
        lead_id=event_lead_id,
        authorized=authorized,
        event_status=current_status,
        workflow_type=workflow_type,
        dry_run=event_dry_run,
        contact_authorization=contact_auth,
        block_reasons=deduped_blocks,
    )


def claim_event_for_dispatch(db: Session, event_id: UUID) -> AutomationEvent | None:
    """Atomically claim an eligible PENDING or due FAILED event into PROCESSING."""
    now = datetime.now(timezone.utc)
    stmt = text(
        """
        UPDATE automation_events
        SET status = 'processing',
            attempt_count = attempt_count + 1,
            updated_at = :now
        WHERE id = :event_id
          AND status IN ('pending', 'failed')
          AND attempt_count < max_attempts
          AND (next_retry_at IS NULL OR next_retry_at <= :now)
        RETURNING id
        """
    )
    claimed_id = db.execute(stmt, {"event_id": event_id, "now": now}).scalar_one_or_none()
    if claimed_id is None:
        db.rollback()
        return None
    db.commit()
    return db.get(AutomationEvent, event_id)


def dispatch_automation_event(
    event_id: UUID,
    *,
    session_factory: sessionmaker[Session],
    n8n_client: N8nWebhookClient,
    policy: ScoringPolicy | None = None,
    settings: Settings | None = None,
) -> AutomationEvent | None:
    """Safely authorize, atomically claim, and dispatch one automation event outside DB tx."""
    active_policy = policy or get_scoring_policy()
    active_settings = settings or get_settings()

    with session_factory() as db:
        auth = authorize_event_execution(
            db,
            event_id,
            policy=active_policy,
            settings=active_settings,
            claim_execution=False,
        )
        if auth is None:
            return None
        if not auth.authorized:
            return db.get(AutomationEvent, event_id)

        claimed = claim_event_for_dispatch(db, event_id)
        if claimed is None:
            return db.get(AutomationEvent, event_id)
        payload = dict(claimed.payload)
        idempotency_key = claimed.idempotency_key
        attempt_count = claimed.attempt_count
        max_attempts = claimed.max_attempts

    try:
        log_event(
            logger,
            logging.INFO,
            "automation.dispatch.attempted",
            "Dispatching automation event to n8n webhook.",
            lead_id=claimed.lead_id,
            analysis_id=claimed.analysis_id,
            score_id=claimed.score_id,
            automation_event_id=event_id,
            attempt_number=attempt_count,
            extra_fields={"max_attempts": max_attempts},
        )
        dispatch_result = n8n_client.dispatch_event(
            payload=payload,
            idempotency_key=idempotency_key,
        )
    except N8nConfigurationError as exc:
        with session_factory() as db:
            event = db.get(AutomationEvent, event_id)
            if event is not None and event.status == AutomationEventStatus.PROCESSING.value:
                event.status = AutomationEventStatus.FAILED.value
                event.last_error_code = "N8N_NOT_CONFIGURED"
                event.last_error_message = str(exc)
                event.next_retry_at = None
                event.updated_at = datetime.now(timezone.utc)
                event.completed_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(event)
            log_event(
                logger,
                logging.ERROR,
                "automation.dispatch.failed",
                "Permanent dispatch failure: n8n configuration missing.",
                lead_id=claimed.lead_id,
                automation_event_id=event_id,
                attempt_number=attempt_count,
                error_code="N8N_NOT_CONFIGURED",
            )
            return event

    with session_factory() as db:
        event = db.get(AutomationEvent, event_id)
        if event is None:
            return None
        now = datetime.now(timezone.utc)
        event.updated_at = now

        if dispatch_result.accepted:
            if dispatch_result.external_execution_id:
                event.external_execution_id = dispatch_result.external_execution_id
            event.last_error_code = None
            event.last_error_message = None
            log_event(
                logger,
                logging.INFO,
                "automation.dispatch.succeeded",
                "n8n webhook accepted automation dispatch.",
                lead_id=event.lead_id,
                analysis_id=event.analysis_id,
                score_id=event.score_id,
                automation_event_id=event.id,
                external_execution_id=event.external_execution_id,
                attempt_number=attempt_count,
            )
            # Remains in PROCESSING until n8n reports workflow completion via /callback.
        elif dispatch_result.retryable and attempt_count < max_attempts:
            delay_seconds = active_settings.N8N_RETRY_BASE_DELAY_SECONDS * (
                2 ** max(0, attempt_count - 1)
            )
            event.status = AutomationEventStatus.PENDING.value
            event.next_retry_at = now + timedelta(seconds=delay_seconds)
            event.last_error_code = dispatch_result.error_code
            event.last_error_message = dispatch_result.error_message
            log_event(
                logger,
                logging.WARNING,
                "automation.dispatch.retry_scheduled",
                "Transient n8n dispatch failure; retry scheduled.",
                lead_id=event.lead_id,
                automation_event_id=event.id,
                attempt_number=attempt_count,
                error_code=dispatch_result.error_code,
                extra_fields={"retry_delay_seconds": delay_seconds},
            )
        else:
            event.status = AutomationEventStatus.FAILED.value
            event.next_retry_at = None
            event.last_error_code = dispatch_result.error_code
            event.last_error_message = dispatch_result.error_message
            event.completed_at = now
            log_event(
                logger,
                logging.ERROR,
                "automation.dispatch.failed",
                "Automation dispatch failed permanently.",
                lead_id=event.lead_id,
                automation_event_id=event.id,
                attempt_number=attempt_count,
                error_code=dispatch_result.error_code,
            )

        db.commit()
        db.refresh(event)
        return event


def dispatch_pending_events(
    *,
    session_factory: sessionmaker[Session],
    n8n_client: N8nWebhookClient,
    limit: int = 10,
    policy: ScoringPolicy | None = None,
    settings: Settings | None = None,
) -> DispatchPendingResponse:
    """Find due pending/retryable events and dispatch them sequentially."""
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        due_ids = list(
            db.execute(
                select(AutomationEvent.id)
                .where(
                    AutomationEvent.status == AutomationEventStatus.PENDING.value,
                    AutomationEvent.attempt_count < AutomationEvent.max_attempts,
                    (
                        (AutomationEvent.next_retry_at.is_(None))
                        | (AutomationEvent.next_retry_at <= now)
                    ),
                )
                .order_by(AutomationEvent.created_at.asc())
                .limit(limit)
            ).scalars()
        )

    dispatched = 0
    blocked = 0
    failed = 0
    processed_ids: list[UUID] = []
    for eid in due_ids:
        result = dispatch_automation_event(
            eid,
            session_factory=session_factory,
            n8n_client=n8n_client,
            policy=policy,
            settings=settings,
        )
        if result is not None:
            processed_ids.append(eid)
            if result.status == AutomationEventStatus.PROCESSING.value:
                dispatched += 1
            elif result.status == AutomationEventStatus.BLOCKED.value:
                blocked += 1
            elif result.status in {
                AutomationEventStatus.FAILED.value,
                AutomationEventStatus.PENDING.value,
            }:
                failed += 1

    return DispatchPendingResponse(
        claimed=len(processed_ids),
        dispatched=dispatched,
        blocked=blocked,
        failed=failed,
        event_ids=processed_ids,
    )


def handle_execution_callback(
    db: Session,
    event_id: UUID,
    callback: AutomationCallbackRequest,
) -> AutomationEvent | None:
    """Process an authenticated n8n execution result callback safely and idempotently."""
    event = db.execute(
        select(AutomationEvent)
        .where(AutomationEvent.id == event_id)
        .with_for_update()
    ).scalar_one_or_none()
    if event is None:
        return None
    event_lead_id = event.lead_id
    event_analysis_id = event.analysis_id
    event_score_id = event.score_id
    event_attempt_count = event.attempt_count
    event_dry_run = event.dry_run
    bind_correlation_context(
        lead_id=event_lead_id,
        analysis_id=event_analysis_id,
        score_id=event_score_id,
        automation_event_id=event.id,
    )

    current_status = AutomationEventStatus(event.status)
    target_status = AutomationEventStatus(callback.status)

    # Idempotent protection: repeated callbacks on SUCCEEDED or already-BLOCKED events cannot regress them
    if current_status == AutomationEventStatus.SUCCEEDED:
        return event
    if (
        current_status == AutomationEventStatus.BLOCKED
        and target_status == AutomationEventStatus.BLOCKED
    ):
        if callback.external_execution_id and not event.external_execution_id:
            event.external_execution_id = callback.external_execution_id
            event.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(event)
        return event

    if (
        event.external_execution_id
        and callback.external_execution_id
        and callback.external_execution_id != event.external_execution_id
    ):
        raise AutomationStateError(
            "Callback execution ID does not match the active execution attempt."
        )

    try:
        validate_status_transition(current_status, target_status)
    except ValueError as exc:
        raise AutomationStateError(str(exc)) from exc

    now = datetime.now(timezone.utc)
    event.status = target_status.value
    event.updated_at = now
    if callback.external_execution_id:
        event.external_execution_id = callback.external_execution_id
    if callback.dry_run_preview is not None:
        event.dry_run_preview = callback.dry_run_preview

    if target_status == AutomationEventStatus.SUCCEEDED:
        event.last_error_code = None
        event.last_error_message = None
        event.next_retry_at = None
        event.completed_at = now
    else:
        event.last_error_code = callback.error_code or f"WORKFLOW_{target_status.value.upper()}"
        event.last_error_message = callback.error_message
        event.completed_at = now

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(event)
    bind_correlation_context(
        lead_id=event.lead_id,
        analysis_id=event.analysis_id,
        score_id=event.score_id,
        automation_event_id=event.id,
        external_execution_id=event.external_execution_id,
    )
    log_event(
        logger,
        logging.INFO if target_status == AutomationEventStatus.SUCCEEDED else logging.WARNING,
        "automation.callback.processed",
        f"Automation callback recorded status '{event.status}'.",
        lead_id=event.lead_id,
        analysis_id=event.analysis_id,
        score_id=event.score_id,
        automation_event_id=event.id,
        external_execution_id=event.external_execution_id,
        error_code=event.last_error_code,
        extra_fields={"status": event.status},
    )
    return event


def recover_interrupted_events(
    db: Session,
    *,
    stale_after_seconds: int = 300,
) -> list[UUID]:
    """Recover events stranded in `processing` after an interrupted dispatcher."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)
    stranded = list(
        db.execute(
            select(AutomationEvent).where(
                AutomationEvent.status == AutomationEventStatus.PROCESSING.value,
                AutomationEvent.updated_at <= cutoff,
            )
        ).scalars()
    )
    recovered_ids: list[UUID] = []
    now = datetime.now(timezone.utc)
    for event in stranded:
        if event.attempt_count < event.max_attempts:
            event.status = AutomationEventStatus.PENDING.value
            event.next_retry_at = now
            event.last_error_code = "INTERRUPTED_RECOVERY"
            event.last_error_message = "Recovered event stranded in processing state."
        else:
            event.status = AutomationEventStatus.FAILED.value
            event.completed_at = now
            event.last_error_code = "INTERRUPTED_MAX_ATTEMPTS"
            event.last_error_message = "Event stranded in processing with max attempts reached."
        event.updated_at = now
        recovered_ids.append(event.id)

    if recovered_ids:
        db.commit()
        log_event(
            logger,
            logging.WARNING,
            "automation.recovery.interrupted",
            f"Recovered {len(recovered_ids)} interrupted automation event(s).",
            extra_fields={"recovered_count": len(recovered_ids)},
        )
    return recovered_ids


def get_automation_event(db: Session, event_id: UUID) -> AutomationEvent | None:
    """Fetch a single automation event by UUID."""
    return db.get(AutomationEvent, event_id)


def list_lead_automation_events(
    db: Session,
    lead_id: UUID,
) -> tuple[bool, list[AutomationEvent]]:
    """Return `(lead_exists, automation_events)` ordered newest first."""
    lead = db.get(Lead, lead_id)
    if lead is None:
        return False, []

    events = list(
        db.execute(
            select(AutomationEvent)
            .where(AutomationEvent.lead_id == lead_id)
            .order_by(AutomationEvent.created_at.desc(), AutomationEvent.id.desc())
        ).scalars()
    )
    return True, events


def to_event_response(record: AutomationEvent) -> AutomationEventResponse:
    """Convert ORM AutomationEvent to AutomationEventResponse."""
    return AutomationEventResponse.model_validate(record)
