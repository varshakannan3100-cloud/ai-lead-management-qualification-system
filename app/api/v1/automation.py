"""Automation orchestration, protected authorization, and n8n callback endpoints."""

import hmac
import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AppError,
    AutomationAuthorizationError,
    DatabaseTransactionError,
    ResourceNotFoundError,
)
from app.db.session import get_db, get_session_factory
from app.schemas.automation import (
    AutomationAuthorizationResponse,
    AutomationCallbackRequest,
    AutomationEventResponse,
    AutomationTriggerRequest,
    DispatchPendingResponse,
    LeadAutomationHistoryResponse,
)
from app.services.automation_service import (
    authorize_event_execution,
    create_automation_event,
    dispatch_automation_event,
    dispatch_pending_events,
    get_automation_event,
    handle_execution_callback,
    list_lead_automation_events,
    to_event_response,
)
from app.services.n8n_client import N8nWebhookClient, get_n8n_client

router = APIRouter(tags=["Automation"])


def _db_error(action: str, _exc: SQLAlchemyError) -> DatabaseTransactionError:
    """Return a sanitized DatabaseTransactionError handled centrally."""
    return DatabaseTransactionError(f"Failed to {action}. Please try again later.")


def verify_automation_auth(
    settings: Annotated[Settings, Depends(get_settings)],
    x_automation_secret: Annotated[str | None, Header(alias="X-Automation-Secret")] = None,
    x_automation_timestamp: Annotated[str | None, Header(alias="X-Automation-Timestamp")] = None,
) -> None:
    """Authenticate internal/n8n requests with constant-time secret and replay checks."""
    expected_secret = settings.N8N_CALLBACK_SECRET
    if not expected_secret:
        raise AppError(
            "Automation callback authentication is not configured.",
            code="AUTOMATION_AUTH_UNCONFIGURED",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if not x_automation_secret or not hmac.compare_digest(
        x_automation_secret, expected_secret
    ):
        raise AutomationAuthorizationError(
            "Invalid automation authentication credentials.",
            code="AUTOMATION_AUTH_INVALID",
        )

    if not x_automation_timestamp:
        raise AutomationAuthorizationError(
            "Missing automation timestamp header.",
            code="AUTOMATION_TIMESTAMP_MISSING",
        )

    try:
        ts_value = int(x_automation_timestamp.strip())
    except ValueError as exc:
        raise AutomationAuthorizationError(
            "Malformed automation timestamp header.",
            code="AUTOMATION_TIMESTAMP_MALFORMED",
        ) from exc

    now_epoch = int(time.time())
    if abs(now_epoch - ts_value) > settings.AUTOMATION_REPLAY_WINDOW_SECONDS:
        raise AutomationAuthorizationError(
            "Expired or skewed automation timestamp.",
            code="AUTOMATION_TIMESTAMP_EXPIRED",
        )


@router.post(
    "/leads/{lead_id}/automation",
    response_model=AutomationEventResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an idempotent automation outbox event for a scored lead",
    description=(
        "Validate the lead's latest AI analysis and qualification score, determine "
        "deterministic workflow routing (HOT, WARM, COLD, or human review), and "
        "persist an idempotent outbox event before optional webhook dispatch."
    ),
)
def trigger_lead_automation(
    lead_id: UUID,
    response: Response,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    n8n_client: Annotated[N8nWebhookClient, Depends(get_n8n_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    payload: Annotated[AutomationTriggerRequest | None, Body()] = None,
) -> AutomationEventResponse:
    """Create (or return existing) automation outbox event for a lead."""
    try:
        with session_factory() as db:
            created_tuple = create_automation_event(db=db, lead_id=lead_id, settings=settings)
    except SQLAlchemyError as exc:
        raise _db_error("create automation event", exc) from exc

    if created_tuple is None:
        raise ResourceNotFoundError("Lead not found.", code="LEAD_NOT_FOUND")

    event, was_created = created_tuple
    if not was_created:
        response.status_code = status.HTTP_200_OK

    if payload is not None and payload.dispatch and was_created:
        try:
            dispatched = dispatch_automation_event(
                event.id,
                session_factory=session_factory,
                n8n_client=n8n_client,
                settings=settings,
            )
            if dispatched is not None:
                event = dispatched
        except SQLAlchemyError as exc:
            raise _db_error("dispatch automation event", exc) from exc

    return to_event_response(event)


@router.get(
    "/leads/{lead_id}/automation",
    response_model=LeadAutomationHistoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve automation event history for a lead",
)
def get_lead_automation_history(
    lead_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> LeadAutomationHistoryResponse:
    """List persisted automation events for a lead, newest first."""
    try:
        lead_exists, events = list_lead_automation_events(db=db, lead_id=lead_id)
    except SQLAlchemyError as exc:
        raise _db_error("retrieve lead automation history", exc) from exc

    if not lead_exists:
        raise ResourceNotFoundError("Lead not found.", code="LEAD_NOT_FOUND")

    items = [to_event_response(item) for item in events]
    return LeadAutomationHistoryResponse(lead_id=lead_id, items=items, total=len(items))


@router.get(
    "/automation/events/{event_id}",
    response_model=AutomationEventResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a single automation event by UUID",
)
def get_automation_event_endpoint(
    event_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> AutomationEventResponse:
    """Return details and current execution state for an automation event."""
    try:
        event = get_automation_event(db=db, event_id=event_id)
    except SQLAlchemyError as exc:
        raise _db_error("retrieve automation event", exc) from exc

    if event is None:
        raise ResourceNotFoundError(
            "Automation event not found.", code="AUTOMATION_EVENT_NOT_FOUND"
        )

    return to_event_response(event)


@router.post(
    "/automation/events/{event_id}/authorize",
    response_model=AutomationAuthorizationResponse,
    status_code=status.HTTP_200_OK,
    summary="Protected n8n pre-execution eligibility verification",
    dependencies=[Depends(verify_automation_auth)],
)
def authorize_automation_event_endpoint(
    event_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AutomationAuthorizationResponse:
    """Re-verify lead, analysis, score, and safety rules right before n8n execution."""
    try:
        decision = authorize_event_execution(db=db, event_id=event_id, settings=settings)
    except SQLAlchemyError as exc:
        raise _db_error("authorize automation event", exc) from exc

    if decision is None:
        raise ResourceNotFoundError(
            "Automation event not found.", code="AUTOMATION_EVENT_NOT_FOUND"
        )

    return decision


@router.post(
    "/automation/events/{event_id}/callback",
    response_model=AutomationEventResponse,
    status_code=status.HTTP_200_OK,
    summary="Protected n8n execution result callback",
    dependencies=[Depends(verify_automation_auth)],
)
def automation_callback_endpoint(
    event_id: UUID,
    payload: AutomationCallbackRequest,
    db: Annotated[Session, Depends(get_db)],
) -> AutomationEventResponse:
    """Record execution outcome reported back by n8n."""
    try:
        event = handle_execution_callback(db=db, event_id=event_id, callback=payload)
    except SQLAlchemyError as exc:
        raise _db_error("record automation callback", exc) from exc

    if event is None:
        raise ResourceNotFoundError(
            "Automation event not found.", code="AUTOMATION_EVENT_NOT_FOUND"
        )

    return to_event_response(event)


@router.post(
    "/automation/events/{event_id}/dispatch",
    response_model=AutomationEventResponse,
    status_code=status.HTTP_200_OK,
    summary="Protected controlled dispatch for a single pending/retryable event",
    dependencies=[Depends(verify_automation_auth)],
)
def dispatch_single_event_endpoint(
    event_id: UUID,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    n8n_client: Annotated[N8nWebhookClient, Depends(get_n8n_client)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AutomationEventResponse:
    """Atomically claim and dispatch one pending or due-retry automation event."""
    try:
        event = dispatch_automation_event(
            event_id=event_id,
            session_factory=session_factory,
            n8n_client=n8n_client,
            settings=settings,
        )
    except SQLAlchemyError as exc:
        raise _db_error("dispatch automation event", exc) from exc

    if event is None:
        raise ResourceNotFoundError(
            "Automation event not found.", code="AUTOMATION_EVENT_NOT_FOUND"
        )

    return to_event_response(event)


@router.post(
    "/automation/dispatch-pending",
    response_model=DispatchPendingResponse,
    status_code=status.HTTP_200_OK,
    summary="Protected batch dispatch for due pending outbox events",
    dependencies=[Depends(verify_automation_auth)],
)
def dispatch_pending_endpoint(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    n8n_client: Annotated[N8nWebhookClient, Depends(get_n8n_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> DispatchPendingResponse:
    """Dispatch due pending outbox events sequentially."""
    try:
        return dispatch_pending_events(
            session_factory=session_factory,
            n8n_client=n8n_client,
            limit=limit,
            settings=settings,
        )
    except SQLAlchemyError as exc:
        raise _db_error("dispatch pending automation events", exc) from exc
