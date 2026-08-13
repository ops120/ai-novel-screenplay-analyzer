"""Client management routes.

POST /api/clients/pairing-codes   -- generate a one-time pairing code
POST /api/clients/pair            -- exchange code for bearer token
GET  /api/clients                 -- list clients (admin)
DELETE /api/clients/{id}          -- revoke + delete a client (admin)
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from api_v1.dependencies import RequireScope, get_current_client
from repositories import clients as client_repo
from repositories import idempotency as idem_repo
from services.client_service import (
    VALID_SCOPES,
    check_rate_limit,
    compute_body_hash,
    compute_code_hash,
    compute_token_hash,
    generate_pairing_code,
    generate_token,
    verify_pairing_code,
)

router = APIRouter(prefix="/clients", tags=["clients"])

PAIRING_CODE_TTL_SECONDS = 300  # 5 minutes


# ─── request / response models ───────────────────────────────────────────────

class PairingCodeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(..., min_length=1, max_length=200)
    scopes: list[str] = Field(default_factory=lambda: ["projects:read"])
    mode: str = Field("external", pattern="^(external|browser)$")


class PairIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    pairing_code: str = Field(..., min_length=1, max_length=200)


# ─── bootstrap helper ────────────────────────────────────────────────────────

def _is_loopback(request: Request) -> bool:
    host = (request.client.host if request.client else "")
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


# ─── idempotency helper ──────────────────────────────────────────────────────

def _check_idempotency(conn, idempotency_key: str | None, body_dict: dict):
    """Return stored response if replay, raise 409 if conflict, None if new."""
    if idempotency_key is None:
        return None
    body_hash = compute_body_hash(body_dict)
    existing = idem_repo.get_record(conn, idempotency_key)
    if existing is not None:
        if existing["request_hash"] == body_hash:
            # replay
            stored = json.loads(existing["response_body"])
            raise _ReplayResponse(stored, existing["status_code"])
        else:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "idempotency_conflict",
                    "message": "Same idempotency key used with different request body",
                },
            )
    return body_hash


class _ReplayResponse(Exception):
    """Internal signal to short-circuit a handler and replay a stored response."""

    def __init__(self, body: dict, status_code: int):
        self.body = body
        self.status_code = status_code


def _store_idempotency(conn, key: str | None, body_hash: str | None,
                       response_body: dict, status_code: int):
    if key is None or body_hash is None:
        return
    idem_repo.create_record(conn, key, body_hash, response_body, status_code)


# ─── routes ──────────────────────────────────────────────────────────────────

@router.post("/pairing-codes")
async def create_pairing_code_route(request: Request):
    """Generate a one-time pairing code.

    Bootstrap rule: if no clients exist and the request comes from loopback,
    no authentication is required.  Otherwise the caller must present a valid
    token with the ``admin`` scope.
    """
    body = await request.json()
    try:
        payload = PairingCodeIn.model_validate(body)
    except Exception as e:
        raise HTTPException(status_code=422, detail={"error": "invalid_payload", "message": str(e)[:300]})

    # Validate scopes
    for s in payload.scopes:
        if s not in VALID_SCOPES:
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_scope", "message": f"Unknown scope: {s}"},
            )

    # Idempotency
    import main

    idempotency_key = request.headers.get("X-Idempotency-Key")
    conn = main.get_db()
    try:
        body_hash = _check_idempotency(conn, idempotency_key, body)
    except _ReplayResponse as r:
        conn.close()
        from fastapi.responses import JSONResponse
        return JSONResponse(content=r.body, status_code=r.status_code)
    except HTTPException:
        conn.close()
        raise

    try:
        client_count = client_repo.count_clients(conn)
        is_bootstrap = client_count == 0 and _is_loopback(request)

        if not is_bootstrap:
            # Require admin auth
            try:
                client = await get_current_client(request)
            except HTTPException:
                raise
            from services.client_service import validate_scopes
            if not validate_scopes("admin", client["scopes"]):
                raise HTTPException(
                    status_code=403,
                    detail={"error": "insufficient_scope", "message": "Scope 'admin' required"},
                )
            # Rate limit per authenticated client
            source = client["id"]
        else:
            source = request.client.host if request.client else "unknown"

        if not check_rate_limit(source):
            raise HTTPException(
                status_code=429,
                detail={"error": "rate_limited", "message": "Too many pairing codes; try again later"},
            )

        raw_code = generate_pairing_code()
        code_hash = compute_code_hash(raw_code)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=PAIRING_CODE_TTL_SECONDS)
        ).strftime("%Y-%m-%dT%H:%M:%S")

        client_repo.create_pairing_code(
            conn, code_hash, payload.name, payload.scopes, payload.mode, expires_at,
        )
        conn.commit()
    finally:
        conn.close()

    result = {
        "status": "success",
        "pairing_code": raw_code,
        "expires_at": expires_at,
        "ttl_seconds": PAIRING_CODE_TTL_SECONDS,
    }

    # Store idempotency
    conn = main.get_db()
    try:
        _store_idempotency(conn, idempotency_key, body_hash, result, 200)
        conn.commit()
    finally:
        conn.close()

    return result


@router.post("/pair")
async def pair_client_route(request: Request):
    """Exchange a pairing code for a bearer token.

    mode=external  -> token returned in response body
    mode=browser   -> token set as HttpOnly SameSite=Strict cookie
    """
    body = await request.json()
    try:
        payload = PairIn.model_validate(body)
    except Exception as e:
        raise HTTPException(status_code=422, detail={"error": "invalid_payload", "message": str(e)[:300]})

    # Idempotency
    import main

    idempotency_key = request.headers.get("X-Idempotency-Key")
    conn = main.get_db()
    try:
        body_hash = _check_idempotency(conn, idempotency_key, body)
    except _ReplayResponse as r:
        conn.close()
        from fastapi.responses import JSONResponse
        return JSONResponse(content=r.body, status_code=r.status_code)
    except HTTPException:
        conn.close()
        raise

    try:
        code_hash = compute_code_hash(payload.pairing_code)
        code_row = client_repo.get_pairing_code(conn, code_hash)

        if code_row is None:
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_code", "message": "Pairing code not found"},
            )
        if code_row["used"]:
            raise HTTPException(
                status_code=422,
                detail={"error": "code_used", "message": "Pairing code already used"},
            )
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        if now_str > code_row["expires_at"]:
            raise HTTPException(
                status_code=422,
                detail={"error": "code_expired", "message": "Pairing code has expired"},
            )

        # Create the client
        from repositories.clients import create_client as _create_client

        client_id = "client_" + __import__("secrets").token_urlsafe(12)
        raw_token = generate_token()
        token_hash = compute_token_hash(raw_token)

        _create_client(
            conn, client_id, code_row["name"], token_hash,
            code_row["scopes"], code_row["mode"],
        )
        client_repo.mark_pairing_code_used(conn, code_hash)
        conn.commit()
    except HTTPException:
        conn.close()
        raise
    except Exception:
        conn.close()
        raise

    result = {
        "status": "success",
        "client_id": client_id,
        "token": raw_token,
        "scopes": code_row["scopes"],
        "mode": code_row["mode"],
    }

    # Store idempotency
    conn = main.get_db()
    try:
        _store_idempotency(conn, idempotency_key, body_hash, result, 200)
        conn.commit()
    finally:
        conn.close()

    from fastapi.responses import JSONResponse

    resp = JSONResponse(content=result, status_code=200)
    if code_row["mode"] == "browser":
        resp.set_cookie(
            key="auth_token",
            value=raw_token,
            httponly=True,
            samesite="strict",
            max_age=86400 * 30,
        )
    return resp


@router.get("")
async def list_clients_route(request: Request):
    """List all non-revoked clients.  Requires admin scope."""
    # Bootstrap: allow unauthenticated list if no clients exist.
    import main

    conn = main.get_db()
    try:
        client_count = client_repo.count_clients(conn)
    finally:
        conn.close()

    if client_count == 0 and _is_loopback(request):
        return {"status": "success", "clients": []}

    # Normal auth
    client = await get_current_client(request)
    from services.client_service import validate_scopes
    if not validate_scopes("admin", client["scopes"]):
        raise HTTPException(
            status_code=403,
            detail={"error": "insufficient_scope", "message": "Scope 'admin' required"},
        )

    conn = main.get_db()
    try:
        clients = client_repo.list_clients(conn)
    finally:
        conn.close()
    # Strip token_hash from response
    safe = [{k: v for k, v in c.items() if k != "token_hash"} for c in clients]
    return {"status": "success", "clients": safe}


@router.delete("/{client_id}")
async def delete_client_route(client_id: str, request: Request):
    """Revoke and delete a client.  Requires admin scope."""
    client = await get_current_client(request)
    from services.client_service import validate_scopes
    if not validate_scopes("admin", client["scopes"]):
        raise HTTPException(
            status_code=403,
            detail={"error": "insufficient_scope", "message": "Scope 'admin' required"},
        )

    import main

    conn = main.get_db()
    try:
        existing = client_repo.get_client_by_id(conn, client_id)
        if existing is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "client_not_found", "message": f"Client {client_id!r} not found"},
            )
        client_repo.revoke_client(conn, client_id)
        client_repo.delete_client(conn, client_id)
        conn.commit()
    except HTTPException:
        conn.close()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return {"status": "success", "deleted": client_id}
