"""Shared dependencies for v1 API: request ID generation, auth placeholder."""

from __future__ import annotations

import uuid

from fastapi import Request


def get_or_create_request_id(request: Request) -> str:
    """Return existing X-Request-Id header or generate a new UUID."""
    rid = request.headers.get("x-request-id")
    if rid:
        return rid
    return uuid.uuid4().hex


# Placeholder: future auth dependency
# async def require_auth(request: Request) -> dict:
#     ...
