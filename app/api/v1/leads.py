"""Lead management endpoints (API v1)."""

import logging
import math
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AfterValidator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.lead import (
    LeadCreate,
    LeadResponse,
    LeadSortBy,
    LeadStatus,
    LeadUpdate,
    PaginatedLeadsResponse,
    SortOrder,
)
from app.services.lead_service import (
    create_lead,
    get_lead_by_id,
    list_leads,
    update_lead,
)

logger = logging.getLogger("app.api.v1.leads")

router = APIRouter(prefix="/leads", tags=["Leads"])


def _normalize_query_text(value: str | None) -> str | None:
    """Trim optional query string values and reject whitespace-only inputs."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError("Filter or search value cannot be blank or whitespace-only.")
    return stripped


NonBlankQueryStr = Annotated[str | None, AfterValidator(_normalize_query_text)]


def _db_server_error(action: str, exc: SQLAlchemyError) -> HTTPException:
    """Log sanitized DB failure details and return an opaque HTTP 500 error."""
    logger.error("Database failure while %s (%s).", action, type(exc).__name__)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to {action}. Please try again later.",
    )


@router.post(
    "",
    response_model=LeadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a new lead",
    description=(
        "Validate an incoming lead payload, persist it in PostgreSQL with a "
        "generated UUID, UTC timestamp, and initial status `'new'`, and return "
        "the stored lead record."
    ),
)
def submit_lead(
    payload: LeadCreate,
    db: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    """Validate and persist an incoming lead."""
    try:
        lead = create_lead(db=db, payload=payload)
    except SQLAlchemyError as exc:
        raise _db_server_error("save lead", exc) from exc

    return LeadResponse.model_validate(lead)


@router.get(
    "",
    response_model=PaginatedLeadsResponse,
    status_code=status.HTTP_200_OK,
    summary="List leads with filtering, search, sorting, and pagination",
    description=(
        "Retrieve paginated leads from PostgreSQL. Supports exact `status` matching, "
        "case-insensitive exact matching on `industry`, `company`, and `email`, "
        "case-insensitive literal substring `search` across `name`, `email`, `company`, "
        "and `requirements`, allowlisted sorting, and database-level pagination."
    ),
)
def get_leads(
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    page_size: Annotated[
        int, Query(ge=1, le=100, description="Items per page (maximum 100).")
    ] = 20,
    lead_status: Annotated[
        LeadStatus | None,
        Query(alias="status", description="Exact match on lead lifecycle status."),
    ] = None,
    industry: Annotated[
        NonBlankQueryStr,
        Query(min_length=1, max_length=100, description="Case-insensitive exact match on industry."),
    ] = None,
    company: Annotated[
        NonBlankQueryStr,
        Query(min_length=1, max_length=150, description="Case-insensitive exact match on company."),
    ] = None,
    email: Annotated[
        NonBlankQueryStr,
        Query(min_length=1, max_length=254, description="Case-insensitive exact match on email."),
    ] = None,
    search: Annotated[
        NonBlankQueryStr,
        Query(
            min_length=1,
            max_length=100,
            description=(
                "Case-insensitive literal substring search across name, email, "
                "company, and requirements."
            ),
        ),
    ] = None,
    sort_by: Annotated[
        LeadSortBy,
        Query(description="Sort field (created_at, name, company, status)."),
    ] = LeadSortBy.CREATED_AT,
    sort_order: Annotated[
        SortOrder,
        Query(description="Sort direction (asc or desc)."),
    ] = SortOrder.DESC,
) -> PaginatedLeadsResponse:
    """List persisted leads with database-level filtering, search, sorting, and pagination."""
    try:
        items, total = list_leads(
            db=db,
            page=page,
            page_size=page_size,
            status=lead_status,
            industry=industry,
            company=company,
            email=email,
            search=search,
            sort_by=sort_by,
            sort_order=sort_order,
        )
    except SQLAlchemyError as exc:
        raise _db_server_error("retrieve leads", exc) from exc

    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return PaginatedLeadsResponse(
        items=[LeadResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get(
    "/{lead_id}",
    response_model=LeadResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a lead by UUID",
    description="Fetch a single persisted lead from PostgreSQL by its UUID.",
)
def get_lead(
    lead_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    """Return a single lead by UUID or HTTP 404 if not found."""
    try:
        lead = get_lead_by_id(db=db, lead_id=lead_id)
    except SQLAlchemyError as exc:
        raise _db_server_error("retrieve lead", exc) from exc

    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

    return LeadResponse.model_validate(lead)


@router.patch(
    "/{lead_id}",
    response_model=LeadResponse,
    status_code=status.HTTP_200_OK,
    summary="Partially update a lead",
    description=(
        "Update only explicitly provided fields on an existing lead. Nullable fields "
        "(`industry`, `budget`, `timeline`) may be cleared with `null`; required "
        "fields and `id`/`created_at` cannot be nulled or modified."
    ),
)
def patch_lead(
    lead_id: UUID,
    payload: LeadUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    """Apply validated partial updates to an existing lead."""
    try:
        lead = update_lead(db=db, lead_id=lead_id, payload=payload)
    except SQLAlchemyError as exc:
        raise _db_server_error("update lead", exc) from exc

    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

    return LeadResponse.model_validate(lead)
