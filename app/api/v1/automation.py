"""Automation orchestration, protected authorization, and n8n callback endpoints."""

import hmac
import logging
import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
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
    AutomationPrerequisiteError,
    AutomationStateError,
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

logger = logging.getLogger("app.api.v1.automation")

router = APIRouter(tags=["Automation"])


def _db_error(action: str, exc: SQLAlchemyError) -> HTTPException:
    """Log sanitized DB failure details and return opaque HTTP 500."""
    logger.error("Database failure while %s (%s).", action, type(exc).__name__)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to {action}. Please try again later.",
    )


def verify_automation_auth(
    settings: Annotated[Settings, Depends(get_settings)],
    x_automation_secret: Annotated[str | None, Header(alias="X-Automation-Secret")] = None,
    x_automation_timestamp: Annotated[str | None, Header(alias="X-Automation-Timestamp")] = None,
) -> None:
    """Authenticate internal/n8n requests with constant-time secret and replay checks."""
    expected_secret = settings.N8N_CALLBACK_SECRET
    if not expected_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Automation callback authentication is not configured.",
        )

    if not x_automation_secret or not hmac.compare_digest(
        x_automation_secret, expected_secret
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid automation authentication credentials.",
        )

    if not x_automation_timestamp:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing automation timestamp header.",
        )

    try:
        ts_value = int(x_automation_timestamp.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed automation timestamp header.",
        ) from exc

    now_epoch = int(time.time())
    if abs(now_epoch - ts_value) > settings.AUTOMATION_REPLAY_WINDOW_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Expired or skewed automation timestamp.",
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
    except AutomationPrerequisiteError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise _db_error("create automation event", exc) from exc

    if created_tuple is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Automation event not found.",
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Automation event not found.",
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
    except AutomationStateError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise _db_error("record automation callback", exc) from exc

    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Automation event not found.",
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Automation event not found.",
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
