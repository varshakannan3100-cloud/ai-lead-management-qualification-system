"""Pydantic schemas for API requests, responses, and structured data contracts."""

from app.schemas.automation import (
    AutomationAuthorizationResponse,
    AutomationCallbackRequest,
    AutomationEventResponse,
    AutomationEventStatus,
    AutomationEventType,
    AutomationTriggerRequest,
    AutomationWorkflowType,
    ContactAuthorizationStatus,
    DispatchPendingResponse,
    LeadAutomationHistoryResponse,
)
from app.schemas.lead import (
    LeadCreate,
    LeadResponse,
    LeadSortBy,
    LeadStatus,
    LeadUpdate,
    PaginatedLeadsResponse,
    SortOrder,
)
from app.schemas.qualification import (
    BudgetClarity,
    BuyingIntent,
    LeadAIAnalysis,
    LeadAnalysisResponse,
    RequirementsClarity,
    UrgencyLevel,
    VerifiedLeadFacts,
)
from app.schemas.scoring import (
    LeadClassification,
    LeadScoreResponse,
    ScoreBreakdown,
)
from app.schemas.system import HealthResponse, RootResponse

__all__ = [
    "AutomationAuthorizationResponse",
    "AutomationCallbackRequest",
    "AutomationEventResponse",
    "AutomationEventStatus",
    "AutomationEventType",
    "AutomationTriggerRequest",
    "AutomationWorkflowType",
    "BudgetClarity",
    "BuyingIntent",
    "ContactAuthorizationStatus",
    "DispatchPendingResponse",
    "HealthResponse",
    "LeadAIAnalysis",
    "LeadAnalysisResponse",
    "LeadAutomationHistoryResponse",
    "LeadClassification",
    "LeadCreate",
    "LeadResponse",
    "LeadScoreResponse",
    "LeadSortBy",
    "LeadStatus",
    "LeadUpdate",
    "PaginatedLeadsResponse",
    "RequirementsClarity",
    "RootResponse",
    "ScoreBreakdown",
    "SortOrder",
    "UrgencyLevel",
    "VerifiedLeadFacts",
]
