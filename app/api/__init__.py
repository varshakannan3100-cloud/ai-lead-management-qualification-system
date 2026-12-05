"""API router package combining versioned feature routers."""

from fastapi import APIRouter

from app.api.v1 import automation_router, leads_router

api_router = APIRouter()
api_router.include_router(leads_router)
api_router.include_router(automation_router)

__all__ = ["api_router"]
