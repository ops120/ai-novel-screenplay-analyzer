"""v1 project routes: GET/POST/PATCH/DELETE with soft-archive semantics."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from typing import Optional

from schemas_v1.projects import (
    ProjectCreate,
    ProjectUpdate,
    ProjectOut,
    ProjectListResponse,
)
from services import project_service

router = APIRouter(tags=["projects"])


def _get_conn():
    """Import get_db from main at call-time to avoid circular import."""
    import main
    return main.get_db()


@router.get("/projects", response_model=ProjectListResponse)
def list_projects(
    cursor: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    include_archived: bool = Query(False),
):
    conn = _get_conn()
    try:
        result = project_service.list_projects(
            conn, cursor=cursor, limit=limit, include_archived=include_archived,
        )
        # Filter out rowid from items (not in ProjectOut schema)
        items = []
        for item in result["items"]:
            item.pop("rowid", None)
            items.append(ProjectOut(**item))
        return ProjectListResponse(
            items=items,
            next_cursor=result["next_cursor"],
            has_more=result["has_more"],
        )
    finally:
        conn.close()


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(body: ProjectCreate):
    conn = _get_conn()
    try:
        row = project_service.create_project(
            conn, name=body.name, description=body.description,
            external_ref=body.external_ref,
        )
        conn.commit()
        row.pop("rowid", None)
        return ProjectOut(**row)
    finally:
        conn.close()


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str):
    conn = _get_conn()
    try:
        row = project_service.get_project(conn, project_id)
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "project_not_found"})
    row.pop("rowid", None)
    return ProjectOut(**row)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, body: ProjectUpdate):
    conn = _get_conn()
    try:
        row = project_service.update_project(
            conn, project_id,
            current_revision=body.revision,
            name=body.name,
            description=body.description,
        )
        if not row:
            # Could be not-found, archived, or revision mismatch
            existing = project_service.get_project(conn, project_id)
            if not existing:
                raise HTTPException(status_code=404, detail={"error": "project_not_found"})
            if existing.get("archived_at"):
                raise HTTPException(status_code=410, detail={"error": "project_archived"})
            raise HTTPException(status_code=409, detail={
                "error": "revision_conflict",
                "current_revision": existing.get("revision", 0),
            })
        conn.commit()
        row.pop("rowid", None)
        return ProjectOut(**row)
    finally:
        conn.close()


@router.delete("/projects/{project_id}", status_code=200)
def delete_project(project_id: str):
    """Soft-archive: sets archived_at, bumps revision.
    Does NOT physically delete source_versions, nodes, edges, or project_text.
    """
    conn = _get_conn()
    try:
        existing = project_service.get_project(conn, project_id)
        if not existing:
            raise HTTPException(status_code=404, detail={"error": "project_not_found"})
        if existing.get("archived_at"):
            # Already archived; idempotent success
            return {"status": "success"}
        project_service.soft_archive_project(conn, project_id)
        conn.commit()
        return {"status": "success"}
    finally:
        conn.close()
