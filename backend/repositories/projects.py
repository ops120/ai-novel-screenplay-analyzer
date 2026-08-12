"""Project repository with soft-archive support.

All SQL lives here; no FastAPI or Pydantic imports.
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Optional, List, Dict, Any


def _new_project_id() -> str:
    """22-char base64, 128-bit entropy, not enumerable."""
    return secrets.token_urlsafe(16)


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return dict(row) if row else {}


def create_project(
    conn: sqlite3.Connection,
    *,
    name: str,
    description: str = "",
    external_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a project. Idempotent when external_ref is provided:
    if a non-archived project with the same external_ref exists, return it.
    """
    if external_ref:
        existing = conn.execute(
            "SELECT * FROM projects WHERE external_ref = ? AND archived_at IS NULL",
            (external_ref,),
        ).fetchone()
        if existing:
            return _row_to_dict(existing)

    pid = _new_project_id()
    conn.execute(
        "INSERT INTO projects (id, name, description, external_ref, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 0, datetime('now'), datetime('now'))",
        (pid, name, description, external_ref),
    )
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return _row_to_dict(row)


def get_project(conn: sqlite3.Connection, project_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single project by id (including archived)."""
    row = conn.execute(
        "SELECT * FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    return _row_to_dict(row) if row else None


def list_projects(
    conn: sqlite3.Connection,
    *,
    cursor: Optional[str] = None,
    limit: int = 50,
    include_archived: bool = False,
) -> Dict[str, Any]:
    """Cursor-based pagination over non-archived projects.

    cursor: opaque rowid string from a previous response's next_cursor.
    Returns {"items": [...], "next_cursor": str|None, "has_more": bool}.
    """
    limit = max(1, min(limit, 500))
    where_parts = []
    params: list = []
    if not include_archived:
        where_parts.append("archived_at IS NULL")
    if cursor:
        try:
            cursor_rowid = int(cursor)
        except (ValueError, TypeError):
            cursor_rowid = 0
        where_parts.append("rowid > ?")
        params.append(cursor_rowid)
    where = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    rows = conn.execute(
        f"SELECT rowid, p.* FROM projects p {where} ORDER BY rowid ASC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()

    has_more = len(rows) > limit
    items = [_row_to_dict(r) for r in rows[:limit]]
    next_cursor = None
    if has_more and items:
        next_cursor = str(items[-1].get("rowid", 0))

    return {"items": items, "next_cursor": next_cursor, "has_more": has_more}


def update_project(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    current_revision: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Optimistic-lock update. Returns updated row or None if revision mismatch / not found.

    Only updates fields that are not None.
    """
    row = conn.execute(
        "SELECT * FROM projects WHERE id = ? AND archived_at IS NULL",
        (project_id,),
    ).fetchone()
    if not row:
        return None
    if row["revision"] != current_revision:
        return None  # revision mismatch

    sets = ["revision = revision + 1", "updated_at = datetime('now')"]
    params: list = []
    if name is not None:
        sets.append("name = ?")
        params.append(name)
    if description is not None:
        sets.append("description = ?")
        params.append(description)

    params.append(project_id)
    conn.execute(
        f"UPDATE projects SET {', '.join(sets)} WHERE id = ?",
        params,
    )
    updated = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return _row_to_dict(updated) if updated else None


def soft_archive_project(
    conn: sqlite3.Connection,
    project_id: str,
) -> bool:
    """Soft-archive: set archived_at and bump revision.

    Does NOT delete source_versions, nodes, edges, or project_text.
    Returns True if a row was updated.
    """
    cur = conn.execute(
        "UPDATE projects SET archived_at = datetime('now'), revision = revision + 1, "
        "updated_at = datetime('now') "
        "WHERE id = ? AND archived_at IS NULL",
        (project_id,),
    )
    return cur.rowcount > 0
