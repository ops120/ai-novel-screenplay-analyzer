"""v1 API router aggregation."""

from fastapi import APIRouter

from api_v1.health import router as health_router
from api_v1.capabilities import router as capabilities_router
from api_v1.clients import router as clients_router
from api_v1.projects import router as projects_router
from api_v1.sources import router as sources_router
from api_v1.chapters import router as chapters_router
from api_v1.jobs import router as jobs_router
from api_v1.results import router as results_router
from api_v1.aliases import router as aliases_router
from api_v1.events import router as events_router
from api_v1.models import router as models_router
from api_v1.transfers import router as transfers_router
from api_v1.maintenance import router as maintenance_router

router = APIRouter()
router.include_router(health_router, tags=["health"])
router.include_router(capabilities_router, tags=["capabilities"])
router.include_router(clients_router, tags=["clients"])
router.include_router(projects_router, tags=["projects"])
router.include_router(sources_router, tags=["sources-v1"])
router.include_router(chapters_router, tags=["chapters-v1"])
router.include_router(jobs_router, tags=["jobs"])
router.include_router(results_router, tags=["results"])
router.include_router(aliases_router, tags=["aliases"])
router.include_router(events_router, tags=["events"])
router.include_router(models_router, tags=["models"])
router.include_router(transfers_router, tags=["transfers"])
router.include_router(maintenance_router, tags=["maintenance"])
