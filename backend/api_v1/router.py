"""v1 APIRouter — aggregates health, capabilities, and future resource routers.

Prefix /api/v1 is applied when mounted on the main app via include_router().
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from api_v1.dependencies import get_or_create_request_id
from api_v1.errors import v1_error_response
from api_v1.health import router as health_router
from api_v1.capabilities import router as capabilities_router

v1_router = APIRouter()

# Include sub-routers
v1_router.include_router(health_router)
v1_router.include_router(capabilities_router)


@v1_router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
async def catch_all_unknown(path: str, request: Request):
    """Return a structured 404 for any unmatched /api/v1/* route."""
    rid = get_or_create_request_id(request)
    return v1_error_response(
        status_code=404,
        code="API_ROUTE_NOT_FOUND",
        message=f"No v1 route matches /api/v1/{path}",
        request_id=rid,
    )
