"""Alias management API routes.

Routes:
  GET    /projects/{pid}/aliases          — list aliases (active, optionally including legacy)
  POST   /projects/{pid}/aliases          — create a new alias rule
  DELETE /projects/{pid}/aliases/{id}     — archive (soft-delete) an alias rule
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from services.alias_service import (
    AliasValidationError,
    create_alias,
    delete_alias,
    list_aliases,
)

router = APIRouter()


def _get_conn():
    """Import main.get_db lazily to avoid circular imports at module level."""
    import main
    return main.get_db()


# --- Request models ---

class AliasCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    alias: str = Field(..., min_length=1, max_length=500)
    canonical: str = Field(..., min_length=1, max_length=500)


# --- Routes ---

@router.get("/projects/{project_id}/aliases")
def list_aliases_route(
    project_id: str,
    include_legacy: bool = Query(False),
):
    """List active alias rules for a project.

    If include_legacy=true, also reads from the legacy node_aliases table.
    """
    conn = _get_conn()
    try:
        aliases = list_aliases(conn, project_id, include_legacy=include_legacy)
        return {"aliases": aliases}
    finally:
        conn.close()


@router.post("/projects/{project_id}/aliases")
def create_alias_route(project_id: str, body: AliasCreateRequest):
    """Create a new alias rule.

    Validation:
      - alias != canonical
      - both non-empty
      - unique per project (active)
    """
    conn = _get_conn()
    try:
        try:
            result = create_alias(conn, project_id, body.alias, body.canonical)
            conn.commit()
            return result
        except AliasValidationError as e:
            conn.rollback()
            status = 409 if e.code == "DUPLICATE_ALIAS" else 422
            raise HTTPException(
                status_code=status,
                detail={"error": e.code, "message": e.message},
            )
    finally:
        conn.close()


@router.delete("/projects/{project_id}/aliases/{alias_id}")
def delete_alias_route(project_id: str, alias_id: str):
    """Archive (soft-delete) an alias rule.

    Writes an audit event to the event log.
    """
    conn = _get_conn()
    try:
        try:
            result = delete_alias(conn, project_id, alias_id)
            conn.commit()
            return result
        except AliasValidationError as e:
            conn.rollback()
            status = 404 if e.code == "NOT_FOUND" else 422
            raise HTTPException(
                status_code=status,
                detail={"error": e.code, "message": e.message},
            )
    finally:
        conn.close()
