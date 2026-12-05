"""Business logic and persistence services."""

from app.services.deterministic_extractor import (
    extract_budget_facts,
    extract_deterministic_facts,
    extract_timeline_days,
)
from app.services.lead_service import (
    create_lead,
    get_lead_by_id,
    list_leads,
    update_lead,
)
from app.services.ollama_client import (
    OllamaClient,
    OllamaError,
    OllamaInvalidResponseError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    get_ollama_client,
)
from app.services.qualification_service import get_latest_lead_analysis, qualify_lead
from app.services.scoring_engine import (
    AnalysisScoringContext,
    LeadScoringInput,
    PureLeadScoreResult,
    calculate_lead_score,
    classify_score,
    evaluate_automation_eligibility,
)
from app.services.scoring_service import (
    MissingAnalysisError,
    ScoringPrerequisiteError,
    StaleAnalysisError,
    UnsupportedAnalysisVersionError,
    get_latest_lead_score,
    score_lead,
)
from app.services.semantic_validator import (
    SemanticValidationResult,
    reconcile_and_validate_analysis,
)

__all__ = [
    "AnalysisScoringContext",
    "LeadScoringInput",
    "MissingAnalysisError",
    "OllamaClient",
    "OllamaError",
    "OllamaInvalidResponseError",
    "OllamaModelNotFoundError",
    "OllamaTimeoutError",
    "OllamaUnavailableError",
    "PureLeadScoreResult",
    "ScoringPrerequisiteError",
    "SemanticValidationResult",
    "StaleAnalysisError",
    "UnsupportedAnalysisVersionError",
    "calculate_lead_score",
    "classify_score",
    "create_lead",
    "evaluate_automation_eligibility",
    "extract_budget_facts",
    "extract_deterministic_facts",
    "extract_timeline_days",
    "get_latest_lead_analysis",
    "get_latest_lead_score",
    "get_lead_by_id",
    "get_ollama_client",
    "list_leads",
    "qualify_lead",
    "reconcile_and_validate_analysis",
    "score_lead",
    "update_lead",
]
