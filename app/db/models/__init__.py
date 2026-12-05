"""ORM models package."""

from app.db.models.lead import Lead
from app.db.models.lead_analysis import LeadAnalysis

__all__ = ["Lead", "LeadAnalysis"]
