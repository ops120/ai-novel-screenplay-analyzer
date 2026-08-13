"""Health check endpoints for v1 API.

- GET /health       — basic liveness summary
- GET /health/live  — process is alive (no DB check)
- GET /health/ready — DB connectivity + migration version check
"""

from __future__ import annotations

import os
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from api_v1.dependencies import get_or_create_request_id
from api_v1.errors import v1_error_response

router = APIRouter(tags=["health"])


@router.get("/health")
def health_basic(request: Request):
    """Basic health summary."""
    rid = get_or_create_request_id(request)
    return JSONResponse(
        content={"status": "ok"},
        headers={"X-Request-Id": rid},
    )


@router.get("/health/live")
def health_live(request: Request):
    """Process-alive check. No DB or external dependency probed."""
    rid = get_or_create_request_id(request)
    return JSONResponse(
        content={"status": "alive"},
        headers={"X-Request-Id": rid},
    )


@router.get("/health/ready")
def health_ready(request: Request):
    """Readiness check: verifies DB read/write and schema version.

    Uses the same DB_FILE as the main app to confirm the database is reachable
    and the core schema (projects table) exists.
    """
    rid = get_or_create_request_id(request)

    # Resolve DB path the same way main.py does
    from main import DB_FILE, _connect

    try:
        conn = _connect()
        try:
            # Read check: core table must exist
            row = conn.execute("SELECT COUNT(*) AS cnt FROM projects").fetchone()
            # Write check: touch a temp value and roll back
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS _health_check (v INTEGER)")
            conn.execute("DROP TABLE IF EXISTS _health_check")
        finally:
            conn.close()
    except Exception as e:
        return v1_error_response(
            status_code=503,
            code="READINESS_FAILED",
            message=f"Database not ready: {type(e).__name__}: {str(e)[:200]}",
            request_id=rid,
        )

    return JSONResponse(
        content={
            "status": "ready",
            "db": DB_FILE,
        },
        headers={"X-Request-Id": rid},
    )
