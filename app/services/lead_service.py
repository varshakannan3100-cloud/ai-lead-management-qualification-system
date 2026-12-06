"""Lead persistence and query service operations."""

from datetime import datetime, timezone
import logging
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.logging import bind_correlation_context, log_event
from app.db.models.lead import Lead
from app.schemas.lead import LeadCreate, LeadSortBy, LeadStatus, LeadUpdate, SortOrder

logger = logging.getLogger("app.services.lead")

_SORT_COLUMN_MAP: dict[LeadSortBy, ColumnElement] = {
    LeadSortBy.CREATED_AT: Lead.created_at,
    LeadSortBy.NAME: Lead.name,
    LeadSortBy.COMPANY: Lead.company,
    LeadSortBy.STATUS: Lead.status,
}


def _escape_like_pattern(term: str) -> str:
    """Escape SQL LIKE wildcards so search strings match literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_lead_filters(
    *,
    status: LeadStatus | None = None,
    industry: str | None = None,
    company: str | None = None,
    email: str | None = None,
    search: str | None = None,
) -> list[ColumnElement[bool]]:
    """Construct parameterized SQLAlchemy filter expressions."""
    filters: list[ColumnElement[bool]] = []

    if status is not None:
        filters.append(Lead.status == status.value)
    if industry is not None:
        filters.append(func.lower(Lead.industry) == industry.lower())
    if company is not None:
        filters.append(func.lower(Lead.company) == company.lower())
    if email is not None:
        filters.append(func.lower(Lead.email) == email.lower())
    if search is not None:
        pattern = f"%{_escape_like_pattern(search)}%"
        filters.append(
            or_(
                Lead.name.ilike(pattern, escape="\\"),
                Lead.email.ilike(pattern, escape="\\"),
                Lead.company.ilike(pattern, escape="\\"),
                Lead.requirements.ilike(pattern, escape="\\"),
            )
        )

    return filters


def _build_lead_ordering(
    sort_by: LeadSortBy,
    sort_order: SortOrder,
) -> list[ColumnElement]:
    """Resolve an allowlisted sort column and deterministic secondary tie-breakers."""
    primary_col = _SORT_COLUMN_MAP[sort_by]
    primary_expr = primary_col.asc() if sort_order == SortOrder.ASC else primary_col.desc()

    order_clauses: list[ColumnElement] = [primary_expr]
    if sort_by != LeadSortBy.CREATED_AT:
        order_clauses.append(Lead.created_at.desc())
    order_clauses.append(Lead.id.asc())
    return order_clauses


def create_lead(db: Session, payload: LeadCreate) -> Lead:
    """Create and persist a new Lead record in PostgreSQL."""
    lead = Lead(
        id=uuid4(),
        **payload.model_dump(),
        status=LeadStatus.NEW.value,
        created_at=datetime.now(timezone.utc),
    )
    bind_correlation_context(lead_id=lead.id)
    db.add(lead)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(lead)
    log_event(
        logger,
        logging.INFO,
        "lead.created",
        "Lead persisted in PostgreSQL.",
        lead_id=lead.id,
        extra_fields={"status": lead.status},
    )
    return lead


def get_lead_by_id(db: Session, lead_id: UUID) -> Lead | None:
    """Retrieve a single lead by its UUID primary key."""
    bind_correlation_context(lead_id=lead_id)
    return db.get(Lead, lead_id)


def list_leads(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    status: LeadStatus | None = None,
    industry: str | None = None,
    company: str | None = None,
    email: str | None = None,
    search: str | None = None,
    sort_by: LeadSortBy = LeadSortBy.CREATED_AT,
    sort_order: SortOrder = SortOrder.DESC,
) -> tuple[list[Lead], int]:
    """Query paginated leads with filtering, search, and deterministic sorting."""
    filters = _build_lead_filters(
        status=status,
        industry=industry,
        company=company,
        email=email,
        search=search,
    )
    order_clauses = _build_lead_ordering(sort_by=sort_by, sort_order=sort_order)

    count_stmt = select(func.count()).select_from(Lead).where(*filters)
    total = int(db.execute(count_stmt).scalar_one())

    offset = (page - 1) * page_size
    items_stmt = (
        select(Lead)
        .where(*filters)
        .order_by(*order_clauses)
        .offset(offset)
        .limit(page_size)
    )
    items = list(db.execute(items_stmt).scalars().all())
    return items, total


def update_lead(db: Session, lead_id: UUID, payload: LeadUpdate) -> Lead | None:
    """Partially update an existing lead and persist changes to PostgreSQL."""
    lead = get_lead_by_id(db, lead_id)
    if lead is None:
        return None

    updates = payload.model_dump(exclude_unset=True)
    if "status" in updates and isinstance(updates["status"], LeadStatus):
        updates["status"] = updates["status"].value

    for field_name, field_value in updates.items():
        setattr(lead, field_name, field_value)

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(lead)
    log_event(
        logger,
        logging.INFO,
        "lead.updated",
        "Lead updated in PostgreSQL.",
        lead_id=lead.id,
        extra_fields={"updated_fields": sorted(updates.keys()), "status": lead.status},
    )
    return lead
