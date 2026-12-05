"""Version 1 API routers."""

from app.api.v1.automation import router as automation_router
from app.api.v1.leads import router as leads_router

__all__ = ["automation_router", "leads_router"]
