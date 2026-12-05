"""Lead persistence service operations."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models.lead import Lead
from app.schemas.lead import LeadCreate


def create_lead(db: Session, payload: LeadCreate) -> Lead:
    """Create and persist a new Lead record in PostgreSQL."""
    lead = Lead(
        id=uuid4(),
        **payload.model_dump(),
        status="new",
        created_at=datetime.now(timezone.utc),
    )
    db.add(lead)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(lead)
    return lead
