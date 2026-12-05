"""Pydantic v2 schemas and state machine definitions for n8n automation."""

from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AutomationEventType(str, Enum):
    """Business event types emitted by the qualification engine."""

    PRIORITY_SALES_ALERT = "priority_sales_alert"
    FOLLOW_UP_PLAN = "follow_up_plan"
    LOW_PRIORITY_LOG = "low_priority_log"
    HUMAN_REVIEW_ALERT = "human_review_alert"


class AutomationWorkflowType(str, Enum):
    """Target n8n workflow routes selected deterministically by FastAPI."""

    HOT_LEAD_WORKFLOW = "hot_lead_workflow"
    WARM_LEAD_WORKFLOW = "warm_lead_workflow"
    COLD_LEAD_WORKFLOW = "cold_lead_workflow"
    HUMAN_REVIEW_WORKFLOW = "human_review_workflow"


class AutomationEventStatus(str, Enum):
    """Explicit outbox and execution states for an automation event."""

    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


VALID_EVENT_TRANSITIONS: dict[AutomationEventStatus, frozenset[AutomationEventStatus]] = {
    AutomationEventStatus.PENDING: frozenset(
        {
            AutomationEventStatus.PROCESSING,
            AutomationEventStatus.BLOCKED,
            AutomationEventStatus.CANCELLED,
        }
    ),
    AutomationEventStatus.PROCESSING: frozenset(
        {
            AutomationEventStatus.SUCCEEDED,
            AutomationEventStatus.FAILED,
            AutomationEventStatus.BLOCKED,
            AutomationEventStatus.PENDING,
        }
    ),
    AutomationEventStatus.FAILED: frozenset(
        {
            AutomationEventStatus.PENDING,
            AutomationEventStatus.CANCELLED,
        }
    ),
    AutomationEventStatus.BLOCKED: frozenset({AutomationEventStatus.CANCELLED}),
    AutomationEventStatus.SUCCEEDED: frozenset(),
    AutomationEventStatus.CANCELLED: frozenset(),
}


def validate_status_transition(
    current: AutomationEventStatus,
    target: AutomationEventStatus,
) -> None:
    """Raise ValueError if transitioning from `current` to `target` is forbidden."""
    if current == target:
        return
    allowed = VALID_EVENT_TRANSITIONS[current]
    if target not in allowed:
        raise ValueError(
            f"Invalid automation state transition from '{current.value}' to '{target.value}'."
        )


class ContactAuthorizationStatus(BaseModel):
    """Separate permission check governing whether external customer contact is allowed."""

    external_contact_permitted: bool = Field(
        default=False,
        description="Always False unless explicit opt-in consent, channel, and non-dry-run pass.",
    )
    allowed_channels: list[str] = Field(
        default_factory=lambda: ["internal_notification"],
        description="Permitted channels (never customer-facing during dry-run).",
    )
    consent_status: Literal["not_verified", "internal_only", "opted_out"] = Field(
        default="internal_only",
        description="Explicit communication consent status.",
    )
    dry_run_only: bool = Field(
        default=True,
        description="True when messages must only be simulated as dry-run previews.",
    )
    block_reason: str | None = Field(
        default="Dry-run mode active and explicit customer outreach consent not verified.",
        description="Explanation when external customer outreach is blocked.",
    )


class AutomationTriggerRequest(BaseModel):
    """Optional request body for `POST /api/v1/leads/{lead_id}/automation`."""

    model_config = ConfigDict(extra="forbid")

    dispatch: bool = Field(
        default=False,
        description=(
            "If true and N8N_WEBHOOK_URL is configured, dispatch immediately after "
            "persisting and closing the creation transaction."
        ),
    )


class AutomationEventResponse(BaseModel):
    """Structured representation of a persisted automation outbox event."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    lead_id: UUID
    analysis_id: UUID
    score_id: UUID
    event_type: AutomationEventType
    workflow_type: AutomationWorkflowType
    status: AutomationEventStatus
    idempotency_key: str
    input_fingerprint: str
    payload: dict[str, Any]
    dry_run: bool
    attempt_count: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    next_retry_at: datetime | None = None
    last_error_code: str | None = None
    last_error_message: str | None = None
    external_execution_id: str | None = None
    dry_run_preview: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class LeadAutomationHistoryResponse(BaseModel):
    """List of automation events recorded for a specific lead."""

    lead_id: UUID
    items: list[AutomationEventResponse]
    total: int = Field(ge=0)


class AutomationAuthorizationResponse(BaseModel):
    """Real-time pre-execution authorization decision returned to n8n."""

    event_id: UUID
    lead_id: UUID
    authorized: bool
    event_status: AutomationEventStatus
    workflow_type: AutomationWorkflowType
    dry_run: bool
    contact_authorization: ContactAuthorizationStatus
    block_reasons: list[str] = Field(default_factory=list)


class AutomationCallbackRequest(BaseModel):
    """Execution result payload posted back by n8n after workflow execution."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Literal["succeeded", "failed", "blocked"]
    external_execution_id: str | None = Field(default=None, max_length=128)
    error_code: str | None = Field(default=None, max_length=64)
    error_message: str | None = Field(default=None, max_length=500)
    dry_run_preview: dict[str, Any] | None = Field(default=None)


class DispatchPendingResponse(BaseModel):
    """Summary returned by controlled outbox dispatch."""

    claimed: int = Field(ge=0)
    dispatched: int = Field(ge=0)
    blocked: int = Field(ge=0)
    failed: int = Field(ge=0)
    event_ids: list[UUID] = Field(default_factory=list)
