"""Lead management and AI qualification endpoints (API v1)."""

import logging
import math
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AfterValidator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import get_db, get_session_factory
from app.schemas.lead import (
    LeadCreate,
    LeadResponse,
    LeadSortBy,
    LeadStatus,
    LeadUpdate,
    PaginatedLeadsResponse,
    SortOrder,
)
from app.schemas.qualification import LeadAnalysisResponse
from app.schemas.scoring import LeadScoreResponse
from app.services.lead_service import (
    create_lead,
    get_lead_by_id,
    list_leads,
    update_lead,
)
from app.services.ollama_client import (
    OllamaClient,
    OllamaInvalidResponseError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    get_ollama_client,
)
from app.services.qualification_service import get_latest_lead_analysis, qualify_lead
from app.services.scoring_service import (
    ScoringPrerequisiteError,
    get_latest_lead_score,
    score_lead,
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


@router.post(
    "/{lead_id}/qualify",
    response_model=LeadAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Analyze a lead with the local Ollama LLM",
    description=(
        "Run structured AI qualification analysis on an existing lead using the "
        "configured local Ollama model, validate output with Pydantic, and persist "
        "a new historical record in `lead_analyses`. Note: Synchronous LLM inference "
        "may take several seconds depending on local hardware."
    ),
)
def qualify_lead_endpoint(
    lead_id: UUID,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    ollama_client: Annotated[OllamaClient, Depends(get_ollama_client)],
) -> LeadAnalysisResponse:
    """Run AI analysis on a lead and persist the validated result."""
    try:
        result = qualify_lead(
            lead_id=lead_id,
            session_factory=session_factory,
            ollama_client=ollama_client,
        )
    except (OllamaUnavailableError, OllamaModelNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except OllamaTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=str(exc),
        ) from exc
    except OllamaInvalidResponseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise _db_server_error("persist lead analysis", exc) from exc

    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

    return result


@router.get(
    "/{lead_id}/analysis",
    response_model=LeadAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve the latest persisted AI analysis for a lead",
    description=(
        "Fetch the latest successfully persisted AI analysis without triggering "
        "new LLM inference. Sets `is_stale=true` if the lead's analyzed business "
        "fields were modified after the analysis snapshot was captured."
    ),
)
def get_lead_analysis_endpoint(
    lead_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> LeadAnalysisResponse:
    """Return the latest persisted AI analysis for a lead."""
    try:
        lead_exists, analysis = get_latest_lead_analysis(db=db, lead_id=lead_id)
    except SQLAlchemyError as exc:
        raise _db_server_error("retrieve lead analysis", exc) from exc

    if not lead_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )
    if analysis is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No AI analysis found for this lead.",
        )

    return analysis


@router.post(
    "/{lead_id}/score",
    response_model=LeadScoreResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Calculate and persist deterministic lead qualification score",
    description=(
        "Validate that a current, hardened AI analysis exists for the lead, "
        "compute a deterministic 0-100 score, HOT/WARM/COLD tier, breakdown, and "
        "automation eligibility using Python business rules, and persist a new "
        "historical record in `lead_scores`. Never triggers LLM inference."
    ),
)
def score_lead_endpoint(
    lead_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> LeadScoreResponse:
    """Compute and persist a deterministic qualification score for a lead."""
    try:
        result = score_lead(db=db, lead_id=lead_id)
    except ScoringPrerequisiteError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise _db_server_error("persist lead score", exc) from exc

    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )

    return result


@router.get(
    "/{lead_id}/score",
    response_model=LeadScoreResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve the latest persisted lead qualification score",
    description=(
        "Fetch the latest persisted deterministic score with its full breakdown, "
        "live staleness check (`is_stale`), and live automation eligibility. Never "
        "triggers LLM inference or silently recalculates a score."
    ),
)
def get_lead_score_endpoint(
    lead_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> LeadScoreResponse:
    """Return the latest persisted lead qualification score."""
    try:
        lead_exists, score_result = get_latest_lead_score(db=db, lead_id=lead_id)
    except SQLAlchemyError as exc:
        raise _db_server_error("retrieve lead score", exc) from exc

    if not lead_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        )
    if score_result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No qualification score found for this lead.",
        )

    return score_result
