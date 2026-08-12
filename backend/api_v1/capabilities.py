"""GET /capabilities — feature-flag discovery for the v1 API."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from api_v1.dependencies import get_or_create_request_id

router = APIRouter(tags=["capabilities"])


@router.get("/capabilities")
def get_capabilities(request: Request):
    """Return the API version and which optional features are currently enabled.

    Clients should check feature flags before using advanced endpoints
    (e.g. result_sets will become true in Task 11).
    """
    rid = get_or_create_request_id(request)
    body = {
        "api_version": "v1",
        "features": {
            "result_sets": False,
            "batch_operations": False,
            "streaming": False,
            "webhooks": False,
        },
    }
    return JSONResponse(
        content=body,
        headers={"X-Request-Id": rid},
    )
