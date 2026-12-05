"""Pydantic v2 schemas for deterministic lead scoring and qualification results."""

from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LeadClassification(str, Enum):
    """Qualification priority tier derived strictly from deterministic scoring thresholds."""

    HOT = "HOT"
    WARM = "WARM"
    COLD = "COLD"


class ScoreBreakdown(BaseModel):
    """Per-criterion point breakdown totaling 0..100."""

    budget: int = Field(ge=0, le=30, description="Budget suitability score (0-30).")
    timeline: int = Field(ge=0, le=25, description="Timeline and urgency score (0-25).")
    requirements: int = Field(ge=0, le=20, description="Requirements completeness score (0-20).")
    service_relevance: int = Field(ge=0, le=15, description="Service relevance score (0-15).")
    completeness: int = Field(ge=0, le=10, description="Lead info completeness score (0-10).")
    total: int = Field(ge=0, le=100, description="Exact sum of all criterion scores (0-100).")

    @model_validator(mode="after")
    def validate_sum_equals_total(self) -> "ScoreBreakdown":
        """Ensure total strictly equals the sum of individual criterion scores."""
        computed = (
            self.budget
            + self.timeline
            + self.requirements
            + self.service_relevance
            + self.completeness
        )
        if self.total != computed:
            raise ValueError(
                f"ScoreBreakdown total ({self.total}) must equal sum of criteria ({computed})."
            )
        return self


class LeadScoreResponse(BaseModel):
    """Structured response representing a persisted deterministic qualification score."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Unique UUID of this scoring record.")
    lead_id: UUID = Field(description="UUID of the scored lead.")
    analysis_id: UUID = Field(description="UUID of the AI analysis snapshot used during scoring.")
    score: int = Field(ge=0, le=100, description="Total deterministic score (0-100).")
    classification: LeadClassification = Field(description="HOT, WARM, or COLD tier.")
    score_breakdown: ScoreBreakdown = Field(description="Criterion-by-criterion score breakdown.")
    qualification_reasons: list[str] = Field(
        default_factory=list,
        description="Human-readable audit reasons explaining awarded points.",
    )
    missing_information: list[str] = Field(
        default_factory=list,
        description="Missing or unverified qualification evidence.",
    )
    requires_human_review: bool = Field(
        description="True when human review is required before automated action."
    )
    automation_eligible: bool = Field(
        description="True only when all safety, freshness, evidence, and lifecycle checks pass."
    )
    automation_block_reasons: list[str] = Field(
        default_factory=list,
        description="Explicit reasons blocking automated outreach/workflows when ineligible.",
    )
    recommended_action: str = Field(
        min_length=1,
        description="Deterministic business next step derived from rules and safety gates.",
    )
    scoring_version: str = Field(description="Scoring policy version used to calculate this score.")
    input_fingerprint: str = Field(
        description="SHA-256 fingerprint of the lead snapshot at scoring time."
    )
    created_at: datetime = Field(description="UTC timestamp when this score was persisted.")
    is_stale: bool = Field(
        description=(
            "True if the lead data, latest AI analysis, or scoring policy changed "
            "after this score was calculated."
        )
    )
