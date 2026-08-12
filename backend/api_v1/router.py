"""v1 API router aggregation."""

from fastapi import APIRouter

from api_v1.jobs import router as jobs_router

router = APIRouter()
router.include_router(jobs_router, tags=["jobs"])
