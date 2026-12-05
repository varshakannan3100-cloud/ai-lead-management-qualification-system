"""Pydantic v2 schemas for structured LLM lead analysis and API responses."""

from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BuyingIntent(str, Enum):
    """Evidence-based buying intent level extracted from lead details."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class BudgetClarity(str, Enum):
    """How clearly the lead specified a budget."""

    CLEAR = "clear"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class UrgencyLevel(str, Enum):
    """Urgency inferred strictly from explicit timeline or business drivers."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class RequirementsClarity(str, Enum):
    """Clarity of the lead's stated business requirements."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


def _normalize_string_list(items: list[str], *, max_item_len: int = 150) -> list[str]:
    """Strip list entries, drop blanks, deduplicate while preserving order, and bound length."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = raw.strip()
        if not text:
            continue
        if len(text) > max_item_len:
            text = text[:max_item_len].rstrip()
        key = text.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


class VerifiedLeadFacts(BaseModel):
    """Deterministic facts parsed directly from structured lead fields (non-LLM)."""

    budget_min: float | None = Field(default=None, ge=0)
    budget_max: float | None = Field(default=None, ge=0)
    budget_currency: str | None = Field(default=None)
    budget_clarity: BudgetClarity = Field(default=BudgetClarity.UNKNOWN)
    timeline_days: int | None = Field(default=None, ge=0, le=3650)
    has_ambiguous_currency_symbol: bool = Field(default=False)
    present_fields: list[str] = Field(default_factory=list)


class LeadAIAnalysis(BaseModel):
    """Validated structured output representing the reconciled lead analysis."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    summary: str = Field(
        min_length=1,
        max_length=500,
        description="Concise factual summary of the lead's business needs.",
    )
    business_need: str = Field(
        min_length=1,
        max_length=300,
        description="Primary extracted business requirement.",
    )
    use_cases: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Concrete use cases explicitly supported by the lead message.",
    )
    buying_intent: BuyingIntent = Field(
        description="Assessed buying intent based strictly on provided evidence.",
    )
    budget_min: float | None = Field(
        default=None,
        ge=0,
        description="Minimum identifiable budget amount (null when not stated).",
    )
    budget_max: float | None = Field(
        default=None,
        ge=0,
        description="Maximum identifiable budget amount (null when not stated).",
    )
    budget_currency: str | None = Field(
        default=None,
        description="3-letter ISO currency code (e.g., USD, EUR, INR) when identifiable.",
    )
    budget_clarity: BudgetClarity = Field(
        description="Clarity of stated budget information.",
    )
    timeline_days: int | None = Field(
        default=None,
        ge=0,
        le=3650,
        description="Estimated timeline in days when reasonably extractable, else null.",
    )
    urgency: UrgencyLevel = Field(
        description="Urgency level inferred conservatively from timeline/context.",
    )
    requirements_clarity: RequirementsClarity = Field(
        description="How clearly the lead articulated its requirements.",
    )
    missing_information: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Important details missing from the lead submission.",
    )
    recommended_next_action: str = Field(
        min_length=1,
        max_length=300,
        description="Concise, practical next step for the sales team.",
    )

    @field_validator("use_cases", "missing_information", mode="after")
    @classmethod
    def clean_list_items(cls, value: list[str]) -> list[str]:
        """Trim, deduplicate, and bound each item in string lists."""
        return _normalize_string_list(value, max_item_len=150)

    @field_validator("budget_currency", mode="before")
    @classmethod
    def validate_currency_code(cls, value: object) -> str | None:
        """Normalize empty/unknown currency values to None and validate 3-letter ISO format."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("budget_currency must be a string or null.")
        stripped = value.strip()
        if stripped == "" or stripped.lower() in {"unknown", "none", "null", "n/a", "na"}:
            return None
        upper = stripped.upper()
        if len(upper) != 3 or not upper.isalpha():
            raise ValueError("budget_currency must be a 3-letter ISO currency code (e.g., USD).")
        return upper

    @model_validator(mode="after")
    def validate_budget_consistency(self) -> "LeadAIAnalysis":
        """Ensure budget_min does not exceed budget_max."""
        if (
            self.budget_min is not None
            and self.budget_max is not None
            and self.budget_min > self.budget_max
        ):
            raise ValueError("budget_min cannot exceed budget_max.")
        return self


class LeadAnalysisResponse(BaseModel):
    """API response returning a persisted AI analysis, verified facts, and review flags."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Unique UUID of this AI analysis record.")
    lead_id: UUID = Field(description="UUID of the analyzed lead.")
    analysis: LeadAIAnalysis = Field(description="Validated and reconciled lead analysis.")
    verified_facts: VerifiedLeadFacts = Field(
        description="Deterministic facts extracted directly from structured lead fields."
    )
    requires_human_review: bool = Field(
        default=False,
        description="True when semantic validation detected conflicts, unsubstantiated claims, or injection risks.",
    )
    verification_notes: list[str] = Field(
        default_factory=list,
        description="Audit notes explaining deterministic reconciliations or semantic flags.",
    )
    model_name: str = Field(description="Ollama model tag used for this analysis.")
    prompt_version: str = Field(description="Version identifier of the prompt template.")
    input_fingerprint: str = Field(
        description="SHA-256 fingerprint of the lead snapshot used for this analysis."
    )
    is_stale: bool = Field(
        description=(
            "True if the lead's analyzed business fields changed after this "
            "snapshot was captured; False when analysis matches current lead data."
        )
    )
    created_at: datetime = Field(description="UTC timestamp when the analysis was stored.")
