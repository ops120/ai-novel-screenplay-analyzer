"""v1 API router — aggregates all v1 sub-routers."""

from fastapi import APIRouter

from api_v1.projects import router as projects_router

v1_router = APIRouter()
v1_router.include_router(projects_router, tags=["projects"])
