"""Orchestration service for AI lead analysis, deterministic reconciliation, and persistence."""

from datetime import datetime, timezone
import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import bind_correlation_context, log_event
from app.core.prompts.lead_qualification import (
    PROMPT_VERSION,
    LeadInferenceInput,
    build_lead_qualification_messages,
    compute_lead_fingerprint,
)
from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis
from app.schemas.qualification import (
    LeadAIAnalysis,
    LeadAnalysisResponse,
    VerifiedLeadFacts,
)
from app.services.deterministic_extractor import extract_deterministic_facts
from app.services.ollama_client import OllamaClient
from app.services.semantic_validator import reconcile_and_validate_analysis

logger = logging.getLogger("app.services.qualification")


def _snapshot_from_lead(lead: Lead) -> tuple[LeadInferenceInput, str]:
    """Extract a minimal non-PII business snapshot and its SHA-256 fingerprint."""
    snapshot = LeadInferenceInput(
        company=lead.company,
        industry=lead.industry,
        requirements=lead.requirements,
        budget=lead.budget,
        timeline=lead.timeline,
    )
    return snapshot, compute_lead_fingerprint(snapshot)


def _facts_from_snapshot(snapshot: LeadInferenceInput) -> VerifiedLeadFacts:
    """Compute verified deterministic facts from structured lead snapshot fields."""
    return extract_deterministic_facts(
        company=snapshot.company,
        industry=snapshot.industry,
        budget=snapshot.budget,
        timeline=snapshot.timeline,
    )


def _to_analysis_response(
    record: LeadAnalysis,
    *,
    verified_facts: VerifiedLeadFacts,
    current_fingerprint: str,
) -> LeadAnalysisResponse:
    """Build a LeadAnalysisResponse with freshness evaluated against current lead state."""
    return LeadAnalysisResponse(
        id=record.id,
        lead_id=record.lead_id,
        analysis=LeadAIAnalysis.model_validate(record.analysis),
        verified_facts=verified_facts,
        requires_human_review=record.requires_human_review,
        verification_notes=list(record.verification_notes or []),
        model_name=record.model_name,
        prompt_version=record.prompt_version,
        input_fingerprint=record.input_fingerprint,
        is_stale=(record.input_fingerprint != current_fingerprint),
        created_at=record.created_at,
    )


def qualify_lead(
    lead_id: UUID,
    *,
    session_factory: sessionmaker[Session],
    ollama_client: OllamaClient,
) -> LeadAnalysisResponse | None:
    """Analyze a lead via local Ollama, reconcile with deterministic facts, and persist.

    Database sessions are opened only briefly before and after LLM inference so
    pooled PostgreSQL connections are never held idle while waiting on the model.
    """
    with session_factory() as db:
        lead = db.get(Lead, lead_id)
        if lead is None:
            return None
        snapshot, analyzed_fingerprint = _snapshot_from_lead(lead)

    bind_correlation_context(lead_id=lead_id)
    log_event(
        logger,
        logging.INFO,
        "qualification.started",
        "Starting AI lead qualification.",
        lead_id=lead_id,
        extra_fields={"model": ollama_client.model, "prompt_version": PROMPT_VERSION},
    )

    analyzed_facts = _facts_from_snapshot(snapshot)
    system_prompt, user_prompt = build_lead_qualification_messages(snapshot)
    raw_llm_analysis = ollama_client.generate_structured_analysis(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=LeadAIAnalysis,
    )
    validation_result = reconcile_and_validate_analysis(
        llm_analysis=raw_llm_analysis,
        facts=analyzed_facts,
        snapshot=snapshot,
    )

    with session_factory() as db:
        current_lead = db.get(Lead, lead_id)
        if current_lead is None:
            return None
        current_snapshot, current_fingerprint = _snapshot_from_lead(current_lead)
        current_facts = _facts_from_snapshot(current_snapshot)

        record = LeadAnalysis(
            id=uuid4(),
            lead_id=lead_id,
            analysis=validation_result.analysis.model_dump(mode="json"),
            requires_human_review=validation_result.requires_human_review,
            verification_notes=validation_result.verification_notes,
            model_name=ollama_client.model,
            prompt_version=PROMPT_VERSION,
            input_fingerprint=analyzed_fingerprint,
            created_at=datetime.now(timezone.utc),
        )
        db.add(record)
        try:
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise
        db.refresh(record)
        bind_correlation_context(lead_id=lead_id, analysis_id=record.id)
        log_event(
            logger,
            logging.WARNING if record.requires_human_review else logging.INFO,
            "qualification.completed",
            "AI lead qualification persisted.",
            lead_id=lead_id,
            analysis_id=record.id,
            extra_fields={
                "model": record.model_name,
                "prompt_version": record.prompt_version,
                "requires_human_review": record.requires_human_review,
            },
        )
        return _to_analysis_response(
            record,
            verified_facts=current_facts,
            current_fingerprint=current_fingerprint,
        )


def get_latest_lead_analysis(
    db: Session,
    lead_id: UUID,
) -> tuple[bool, LeadAnalysisResponse | None]:
    """Return `(lead_exists, latest_analysis)` without invoking LLM inference."""
    bind_correlation_context(lead_id=lead_id)
    lead = db.get(Lead, lead_id)
    if lead is None:
        return False, None

    stmt = (
        select(LeadAnalysis)
        .where(LeadAnalysis.lead_id == lead_id)
        .order_by(LeadAnalysis.created_at.desc(), LeadAnalysis.id.desc())
        .limit(1)
    )
    latest = db.execute(stmt).scalar_one_or_none()
    if latest is None:
        return True, None

    bind_correlation_context(analysis_id=latest.id)

    current_snapshot, current_fingerprint = _snapshot_from_lead(lead)
    current_facts = _facts_from_snapshot(current_snapshot)
    return True, _to_analysis_response(
        latest,
        verified_facts=current_facts,
        current_fingerprint=current_fingerprint,
    )
