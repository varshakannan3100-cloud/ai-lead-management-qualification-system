"""Lead submission endpoints (API v1)."""

from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, status

from app.schemas.lead import LeadCreate, LeadResponse

router = APIRouter(prefix="/leads", tags=["Leads"])


@router.post(
    "",
    response_model=LeadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a new lead",
    description=(
        "Validate an incoming lead payload, assign a UUID and UTC timestamp, "
        "and return the structured lead record with initial status `'new'`. "
        "Note: Database persistence in PostgreSQL will be added in Step 4."
    ),
)
async def submit_lead(payload: LeadCreate) -> LeadResponse:
    """Validate incoming lead data and construct an initial LeadResponse."""
    return LeadResponse(
        id=uuid4(),
        **payload.model_dump(),
        status="new",
        created_at=datetime.now(timezone.utc),
    )
