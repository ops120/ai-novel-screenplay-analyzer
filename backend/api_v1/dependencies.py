"""FastAPI dependencies for client authentication and scope enforcement.

Resolution order for the bearer token:
  1. ``Authorization: Bearer <token>`` header  (external clients)
  2. ``auth_token`` cookie                      (browser clients)
"""

from __future__ import annotations

import secrets
import time

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_bearer = HTTPBearer(auto_error=False)


def get_or_create_request_id(request: Request) -> str:
    """Return client-supplied X-Request-Id or generate one."""
    rid = request.headers.get("x-request-id")
    if rid:
        return rid
    return secrets.token_hex(8)


async def get_current_client(request: Request) -> dict:
    """Return the authenticated ``api_clients`` row, or raise 401."""
    # --- extract token ---
    token: str | None = None
    auth: HTTPAuthorizationCredentials | None = await _bearer(request)
    if auth is not None:
        token = auth.credentials
    if token is None:
        token = request.cookies.get("auth_token")
    if token is None:
        raise HTTPException(
            status_code=401,
            detail={"error": "missing_token", "message": "Authentication required"},
        )

    # --- validate against DB ---
    from services.client_service import compute_token_hash

    token_hash = compute_token_hash(token)

    # Lazy import to avoid circular dependency at module-load time.
    import main

    conn = main.get_db()
    try:
        from repositories.clients import get_client_by_token_hash, update_last_used

        client = get_client_by_token_hash(conn, token_hash)
    finally:
        conn.close()

    if client is None:
        raise HTTPException(
            status_code=401,
            detail={"error": "invalid_token", "message": "Invalid or revoked token"},
        )

    # best-effort last-used update (fire-and-forget semantics)
    try:
        conn = main.get_db()
        try:
            update_last_used(conn, client["id"])
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass

    return client


class RequireScope:
    """Dependency factory: ``Depends(RequireScope("projects:write"))``."""

    def __init__(self, scope: str):
        self.scope = scope

    async def __call__(self, request: Request) -> dict:
        client = await get_current_client(request)
        from services.client_service import validate_scopes

        if not validate_scopes(self.scope, client["scopes"]):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "insufficient_scope",
                    "message": f"Scope '{self.scope}' required",
                },
            )
        return client
