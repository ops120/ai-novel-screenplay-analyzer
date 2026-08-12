"""API v1 router — includes sources and chapters sub-routers."""

from __future__ import annotations

from fastapi import APIRouter

from api_v1.sources import router as sources_router
from api_v1.chapters import router as chapters_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(sources_router)
api_v1_router.include_router(chapters_router)
