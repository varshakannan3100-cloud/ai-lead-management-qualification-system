"""Lead submission endpoints (API v1)."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.lead import LeadCreate, LeadResponse
from app.services.lead_service import create_lead

logger = logging.getLogger("app.api.v1.leads")

router = APIRouter(prefix="/leads", tags=["Leads"])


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
    """Validate and persist an incoming lead via synchronous threadpool execution."""
    try:
        lead = create_lead(db=db, payload=payload)
    except SQLAlchemyError as exc:
        logger.error("Database persistence failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save lead. Please try again later.",
        ) from exc

    return LeadResponse.model_validate(lead)
