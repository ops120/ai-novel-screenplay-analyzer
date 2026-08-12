"""v1 API router aggregator.

Includes all v1 sub-routers.
"""

from fastapi import APIRouter

from api_v1.models import router as models_router

router = APIRouter(prefix="/api")
router.include_router(models_router)
