"""Central API v1 router.  Includes all sub-routers."""

from fastapi import APIRouter
from api_v1 import events

router = APIRouter()
router.include_router(events.router)
