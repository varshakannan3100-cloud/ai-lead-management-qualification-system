"""Configurable, validated business policy for deterministic lead scoring."""

from functools import lru_cache

from pydantic import BaseModel, Field, model_validator


class PolicyWeights(BaseModel):
    """Maximum point allocations across all scoring dimensions (must sum to 100)."""

    budget: int = Field(default=30, ge=0, le=100)
    timeline: int = Field(default=25, ge=0, le=100)
    requirements: int = Field(default=20, ge=0, le=100)
    service_relevance: int = Field(default=15, ge=0, le=100)
    completeness: int = Field(default=10, ge=0, le=100)

    @model_validator(mode="after")
    def validate_total_is_100(self) -> "PolicyWeights":
        """Guarantee that maximum points across all criteria total exactly 100."""
        total = (
            self.budget
            + self.timeline
            + self.requirements
            + self.service_relevance
            + self.completeness
        )
        if total != 100:
            raise ValueError(f"PolicyWeights must sum to 100 (got {total}).")
        return self


class ClassificationThresholds(BaseModel):
    """Non-overlapping score cutoffs for HOT, WARM, and COLD classifications."""

    hot_min: int = Field(default=75, ge=1, le=100)
    warm_min: int = Field(default=40, ge=1, le=99)

    @model_validator(mode="after")
    def validate_thresholds(self) -> "ClassificationThresholds":
        """Ensure COLD (0..warm_min-1), WARM (warm_min..hot_min-1), HOT (hot_min..100) are valid."""
        if self.warm_min >= self.hot_min:
            raise ValueError(
                f"warm_min ({self.warm_min}) must be strictly less than hot_min ({self.hot_min})."
            )
        return self


class CurrencyBudgetTiers(BaseModel):
    """Currency-specific budget thresholds without implicit exchange-rate assumptions."""

    high_min: float = Field(gt=0)
    medium_min: float = Field(gt=0)
    starter_min: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_descending(self) -> "CurrencyBudgetTiers":
        """Ensure high_min >= medium_min >= starter_min."""
        if not (self.high_min >= self.medium_min >= self.starter_min):
            raise ValueError("Budget tiers must satisfy high_min >= medium_min >= starter_min.")
        return self


class TimelineTier(BaseModel):
    """Duration threshold mapping maximum timeline_days to awarded points."""

    max_days: int = Field(ge=0, le=3650)
    points: int = Field(ge=0, le=100)


class ServiceCategoryRule(BaseModel):
    """Configurable service-fit category and matching keywords."""

    name: str = Field(min_length=1)
    keywords: tuple[str, ...] = Field(min_length=1)


class ScoringPolicy(BaseModel):
    """Centralized, versioned lead qualification scoring policy."""

    version: str = Field(default="lead_scoring_v1.0", min_length=1)
    weights: PolicyWeights = Field(default_factory=PolicyWeights)
    thresholds: ClassificationThresholds = Field(default_factory=ClassificationThresholds)
    supported_prompt_versions: frozenset[str] = Field(
        default=frozenset({"lead_qualification_v1.1"})
    )
    automation_allowed_statuses: frozenset[str] = Field(
        default=frozenset({"new", "qualified"})
    )
    minimum_automation_score: int = Field(default=40, ge=0, le=100)

    # Currency-specific thresholds (no FX conversion or cross-currency comparison)
    currency_budget_tiers: dict[str, CurrencyBudgetTiers] = Field(
        default_factory=lambda: {
            "USD": CurrencyBudgetTiers(high_min=10000.0, medium_min=5000.0, starter_min=1500.0),
            "EUR": CurrencyBudgetTiers(high_min=9000.0, medium_min=4500.0, starter_min=1400.0),
            "GBP": CurrencyBudgetTiers(high_min=8000.0, medium_min=4000.0, starter_min=1200.0),
            "CAD": CurrencyBudgetTiers(high_min=12000.0, medium_min=6000.0, starter_min=2000.0),
            "AUD": CurrencyBudgetTiers(high_min=12000.0, medium_min=6000.0, starter_min=2000.0),
            "SGD": CurrencyBudgetTiers(high_min=12000.0, medium_min=6000.0, starter_min=2000.0),
            "INR": CurrencyBudgetTiers(high_min=500000.0, medium_min=200000.0, starter_min=50000.0),
        }
    )

    # Timeline tiers evaluated in ascending order of max_days
    timeline_tiers: tuple[TimelineTier, ...] = Field(
        default=(
            TimelineTier(max_days=30, points=25),
            TimelineTier(max_days=60, points=19),
            TimelineTier(max_days=90, points=13),
            TimelineTier(max_days=180, points=8),
            TimelineTier(max_days=3650, points=4),
        )
    )

    # Configurable business service-fit categories (adaptable beyond any single company)
    service_categories: tuple[ServiceCategoryRule, ...] = Field(
        default=(
            ServiceCategoryRule(
                name="AI Automation",
                keywords=("ai automation", "ai workflow", "ai qualification", "llm", "ai-powered"),
            ),
            ServiceCategoryRule(
                name="AI Agents",
                keywords=("ai agent", "ai agents", "autonomous agent", "agentic"),
            ),
            ServiceCategoryRule(
                name="Workflow Automation",
                keywords=(
                    "workflow automation",
                    "workflow",
                    "routing pipeline",
                    "lead routing",
                    "n8n",
                    "zapier",
                    "crm routing",
                ),
            ),
            ServiceCategoryRule(
                name="Business Process Automation",
                keywords=(
                    "business process",
                    "process automation",
                    "onboarding",
                    "operations automation",
                    "invoice automation",
                ),
            ),
            ServiceCategoryRule(
                name="Lead Generation & Qualification",
                keywords=(
                    "lead generation",
                    "lead qualification",
                    "inbound lead",
                    "inbound leads",
                    "lead triage",
                    "lead scoring",
                ),
            ),
            ServiceCategoryRule(
                name="Outreach Automation",
                keywords=("outreach", "follow-up automation", "email automation", "drip campaign"),
            ),
            ServiceCategoryRule(
                name="Customer Support Automation",
                keywords=("customer support", "support ticket", "helpdesk", "chatbot", "ticket triage"),
            ),
            ServiceCategoryRule(
                name="Knowledge Assistants",
                keywords=("knowledge assistant", "knowledge base", "rag", "document qa", "internal search"),
            ),
            ServiceCategoryRule(
                name="Custom AI Solutions",
                keywords=("custom ai", "ai integration", "ai solution", "ai pipeline", "ai system"),
            ),
        )
    )

    @model_validator(mode="after")
    def validate_policy_consistency(self) -> "ScoringPolicy":
        """Ensure timeline tier points cannot exceed the configured timeline weight."""
        for tier in self.timeline_tiers:
            if tier.points > self.weights.timeline:
                raise ValueError(
                    f"TimelineTier points ({tier.points}) exceed weights.timeline ({self.weights.timeline})."
                )
        return self


@lru_cache(maxsize=1)
def get_scoring_policy() -> ScoringPolicy:
    """Return the validated default scoring policy."""
    return ScoringPolicy()
