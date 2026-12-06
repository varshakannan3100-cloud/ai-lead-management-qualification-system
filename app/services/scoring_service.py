"""Database orchestration service for deterministic lead scoring."""

from datetime import datetime, timezone
import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    MissingAnalysisError,
    ScoringPrerequisiteError,
    StaleAnalysisError,
    UnsupportedAnalysisVersionError,
)
from app.core.logging import bind_correlation_context, log_event
from app.core.prompts.lead_qualification import LeadInferenceInput, compute_lead_fingerprint
from app.core.scoring_policy import ScoringPolicy, get_scoring_policy
from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis
from app.db.models.lead_score import LeadScore
from app.schemas.scoring import LeadClassification, LeadScoreResponse, ScoreBreakdown
from app.services.deterministic_extractor import extract_deterministic_facts
from app.services.scoring_engine import (
    AnalysisScoringContext,
    LeadScoringInput,
    calculate_lead_score,
    evaluate_automation_eligibility,
)


logger = logging.getLogger("app.services.scoring")

__all__ = [
    "MissingAnalysisError",
    "ScoringPrerequisiteError",
    "StaleAnalysisError",
    "UnsupportedAnalysisVersionError",
    "get_latest_lead_score",
    "score_lead",
]


def _build_lead_input(lead: Lead) -> tuple[LeadScoringInput, str]:
    """Create a pure LeadScoringInput snapshot and its SHA-256 fingerprint."""
    snapshot = LeadInferenceInput(
        company=lead.company,
        industry=lead.industry,
        requirements=lead.requirements,
        budget=lead.budget,
        timeline=lead.timeline,
    )
    fingerprint = compute_lead_fingerprint(snapshot)
    return (
        LeadScoringInput(
            name=lead.name,
            email=lead.email,
            company=lead.company,
            industry=lead.industry,
            requirements=lead.requirements,
            budget=lead.budget,
            timeline=lead.timeline,
            status=lead.status,
            input_fingerprint=fingerprint,
        ),
        fingerprint,
    )


def _get_latest_analysis_record(db: Session, lead_id: UUID) -> LeadAnalysis | None:
    """Fetch the most recent persisted LeadAnalysis row for a lead."""
    stmt = (
        select(LeadAnalysis)
        .where(LeadAnalysis.lead_id == lead_id)
        .order_by(LeadAnalysis.created_at.desc(), LeadAnalysis.id.desc())
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def score_lead(
    db: Session,
    lead_id: UUID,
    *,
    policy: ScoringPolicy | None = None,
) -> LeadScoreResponse | None:
    """Validate latest hardened AI analysis, calculate deterministic score, and persist."""
    active_policy = policy or get_scoring_policy()

    lead = db.get(Lead, lead_id)
    if lead is None:
        return None

    bind_correlation_context(lead_id=lead_id)
    lead_input, current_fingerprint = _build_lead_input(lead)
    latest_analysis = _get_latest_analysis_record(db, lead_id)
    if latest_analysis is None:
        raise MissingAnalysisError(
            "Lead has no AI analysis yet. Run POST /api/v1/leads/{lead_id}/qualify before scoring."
        )
    bind_correlation_context(analysis_id=latest_analysis.id)
    if latest_analysis.input_fingerprint != current_fingerprint:
        raise StaleAnalysisError(
            "Latest AI analysis is stale because lead data changed. Re-run qualification before scoring."
        )
    if latest_analysis.prompt_version not in active_policy.supported_prompt_versions:
        raise UnsupportedAnalysisVersionError(
            f"Latest AI analysis uses unsupported prompt version '{latest_analysis.prompt_version}'. "
            "Re-run qualification with a hardened prompt version before scoring."
        )

    verified_facts = extract_deterministic_facts(
        company=lead.company,
        industry=lead.industry,
        budget=lead.budget,
        timeline=lead.timeline,
    )
    analysis_context = AnalysisScoringContext(
        prompt_version=latest_analysis.prompt_version,
        input_fingerprint=latest_analysis.input_fingerprint,
        requires_human_review=latest_analysis.requires_human_review,
    )
    computed = calculate_lead_score(
        lead=lead_input,
        facts=verified_facts,
        analysis=analysis_context,
        policy=active_policy,
    )

    record = LeadScore(
        id=uuid4(),
        lead_id=lead_id,
        analysis_id=latest_analysis.id,
        score=computed.score,
        classification=computed.classification.value,
        score_breakdown=computed.score_breakdown.model_dump(mode="json"),
        qualification_reasons=computed.qualification_reasons,
        missing_information=computed.missing_information,
        requires_human_review=computed.requires_human_review,
        automation_eligible=computed.automation_eligible,
        automation_block_reasons=computed.automation_block_reasons,
        recommended_action=computed.recommended_action,
        scoring_version=computed.scoring_version,
        input_fingerprint=current_fingerprint,
        created_at=datetime.now(timezone.utc),
    )
    db.add(record)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(record)
    bind_correlation_context(
        lead_id=lead_id,
        analysis_id=latest_analysis.id,
        score_id=record.id,
    )
    log_event(
        logger,
        logging.INFO,
        "scoring.completed",
        "Deterministic lead score persisted.",
        lead_id=lead_id,
        analysis_id=latest_analysis.id,
        score_id=record.id,
        extra_fields={
            "score": record.score,
            "classification": record.classification,
            "automation_eligible": record.automation_eligible,
            "requires_human_review": record.requires_human_review,
        },
    )

    return LeadScoreResponse(
        id=record.id,
        lead_id=record.lead_id,
        analysis_id=record.analysis_id,
        score=record.score,
        classification=LeadClassification(record.classification),
        score_breakdown=ScoreBreakdown.model_validate(record.score_breakdown),
        qualification_reasons=list(record.qualification_reasons),
        missing_information=list(record.missing_information),
        requires_human_review=record.requires_human_review,
        automation_eligible=record.automation_eligible,
        automation_block_reasons=list(record.automation_block_reasons),
        recommended_action=record.recommended_action,
        scoring_version=record.scoring_version,
        input_fingerprint=record.input_fingerprint,
        created_at=record.created_at,
        is_stale=False,
    )


def get_latest_lead_score(
    db: Session,
    lead_id: UUID,
    *,
    policy: ScoringPolicy | None = None,
) -> tuple[bool, LeadScoreResponse | None]:
    """Retrieve the latest persisted score with live freshness and eligibility checks."""
    active_policy = policy or get_scoring_policy()
    bind_correlation_context(lead_id=lead_id)

    lead = db.get(Lead, lead_id)
    if lead is None:
        return False, None

    stmt = (
        select(LeadScore)
        .where(LeadScore.lead_id == lead_id)
        .order_by(LeadScore.created_at.desc(), LeadScore.id.desc())
        .limit(1)
    )
    record = db.execute(stmt).scalar_one_or_none()
    if record is None:
        return True, None

    lead_input, current_fingerprint = _build_lead_input(lead)
    latest_analysis = _get_latest_analysis_record(db, lead_id)
    linked_analysis = db.get(LeadAnalysis, record.analysis_id)

    is_stale = (
        record.input_fingerprint != current_fingerprint
        or latest_analysis is None
        or record.analysis_id != latest_analysis.id
        or record.scoring_version != active_policy.version
    )

    verified_facts = extract_deterministic_facts(
        company=lead.company,
        industry=lead.industry,
        budget=lead.budget,
        timeline=lead.timeline,
    )
    analysis_context = AnalysisScoringContext(
        prompt_version=(
            linked_analysis.prompt_version if linked_analysis is not None else "missing"
        ),
        input_fingerprint=(
            linked_analysis.input_fingerprint if linked_analysis is not None else ""
        ),
        requires_human_review=(
            record.requires_human_review
            or (linked_analysis.requires_human_review if linked_analysis is not None else True)
        ),
    )

    live_eligible, live_block_reasons, live_review = evaluate_automation_eligibility(
        lead=lead_input,
        facts=verified_facts,
        analysis=analysis_context,
        score=record.score,
        is_stale=is_stale,
        policy=active_policy,
    )

    return True, LeadScoreResponse(
        id=record.id,
        lead_id=record.lead_id,
        analysis_id=record.analysis_id,
        score=record.score,
        classification=LeadClassification(record.classification),
        score_breakdown=ScoreBreakdown.model_validate(record.score_breakdown),
        qualification_reasons=list(record.qualification_reasons),
        missing_information=list(record.missing_information),
        requires_human_review=live_review,
        automation_eligible=live_eligible,
        automation_block_reasons=live_block_reasons,
        recommended_action=record.recommended_action,
        scoring_version=record.scoring_version,
        input_fingerprint=record.input_fingerprint,
        created_at=record.created_at,
        is_stale=is_stale,
    )
