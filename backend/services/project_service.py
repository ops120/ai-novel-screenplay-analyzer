"""Project service layer.

Owns transactions, business rules, and delegates to the repository.
Called by both v1 routes and legacy compatibility adapters in main.py.
"""

from __future__ import annotations

from typing import Optional, Dict, Any

from repositories import projects as project_repo


def create_project(
    conn,
    *,
    name: str,
    description: str = "",
    external_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """Create (or return existing by external_ref). Caller must commit."""
    return project_repo.create_project(
        conn, name=name, description=description, external_ref=external_ref,
    )


def get_project(conn, project_id: str) -> Optional[Dict[str, Any]]:
    return project_repo.get_project(conn, project_id)


def list_projects(
    conn,
    *,
    cursor: Optional[str] = None,
    limit: int = 50,
    include_archived: bool = False,
) -> Dict[str, Any]:
    return project_repo.list_projects(
        conn, cursor=cursor, limit=limit, include_archived=include_archived,
    )


def update_project(
    conn,
    project_id: str,
    *,
    current_revision: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Optimistic-lock update. Caller must commit. Returns None on revision mismatch."""
    return project_repo.update_project(
        conn, project_id, current_revision=current_revision,
        name=name, description=description,
    )


def soft_archive_project(conn, project_id: str) -> bool:
    """Soft-archive and bump revision. Caller must commit."""
    return project_repo.soft_archive_project(conn, project_id)
