"""API v1 router -- aggregates transfers and maintenance sub-routers."""

from fastapi import APIRouter

from api_v1.transfers import router as transfers_router
from api_v1.maintenance import router as maintenance_router

router = APIRouter(prefix="/api")

router.include_router(transfers_router)
router.include_router(maintenance_router)
