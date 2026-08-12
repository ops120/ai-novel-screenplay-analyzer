"""Chapter routes for project-level chapter boundary access."""

from __future__ import annotations

from fastapi import APIRouter

from services import chapter_service

router = APIRouter(prefix="/chapters", tags=["chapters-v1"])


@router.get("/{project_id}")
def get_project_chapters(project_id: str):
    """Get chapter boundaries for a project.

    Reads from latest source version boundaries; falls back to project_text detection.
    """
    from main import get_db
    conn = get_db()
    try:
        boundaries = chapter_service.get_boundaries_for_project(conn, project_id)
        return {
            "status": "success",
            "projectId": project_id,
            "boundaries": boundaries,
            "count": len(boundaries),
        }
    finally:
        conn.close()
