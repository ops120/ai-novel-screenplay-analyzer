"""Repository for immutable source versions and chapter boundaries."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Dict, List, Optional


# ---------- Schema ----------


def init_sources_schema(conn: sqlite3.Connection) -> None:
    """Create sources + source_versions + chapter_boundary_sets + chapter_boundaries tables."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sources (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT 'untitled',
            created_at INTEGER NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS source_versions (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            version_number INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            text TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            external_revision_id TEXT,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE,
            UNIQUE(source_id, version_number),
            UNIQUE(source_id, external_revision_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chapter_boundary_sets (
            id TEXT PRIMARY KEY,
            source_version_id TEXT NOT NULL,
            detector_version TEXT NOT NULL DEFAULT 'v1',
            manual INTEGER NOT NULL DEFAULT 0,
            boundaries_json TEXT NOT NULL DEFAULT '[]',
            created_at INTEGER NOT NULL,
            FOREIGN KEY (source_version_id) REFERENCES source_versions(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sv_content_hash
        ON source_versions(source_id, content_hash)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_cbs_sv_detector
        ON chapter_boundary_sets(source_version_id, detector_version)
    """)


# ---------- Source ----------


def insert_source(conn: sqlite3.Connection, source_id: str, project_id: str,
                  name: str, created_at: int) -> None:
    conn.execute(
        "INSERT INTO sources (id, project_id, name, created_at) VALUES (?, ?, ?, ?)",
        (source_id, project_id, name, created_at),
    )


def get_source(conn: sqlite3.Connection, source_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, project_id, name, created_at FROM sources WHERE id=?",
        (source_id,),
    ).fetchone()
    return dict(row) if row else None


def list_sources_for_project(conn: sqlite3.Connection, project_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, project_id, name, created_at FROM sources WHERE project_id=? ORDER BY created_at",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------- Source Version ----------


def insert_version(conn: sqlite3.Connection, version_id: str, source_id: str,
                   version_number: int, content_hash: str, text: str,
                   char_count: int, external_revision_id: Optional[str],
                   created_at: int) -> None:
    conn.execute(
        """INSERT INTO source_versions
           (id, source_id, version_number, content_hash, text, char_count, external_revision_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (version_id, source_id, version_number, content_hash, text, char_count,
         external_revision_id, created_at),
    )


def find_version_by_hash(conn: sqlite3.Connection, source_id: str,
                         content_hash: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, source_id, version_number, content_hash, text, char_count, "
        "external_revision_id, created_at FROM source_versions "
        "WHERE source_id=? AND content_hash=?",
        (source_id, content_hash),
    ).fetchone()
    return dict(row) if row else None


def get_version(conn: sqlite3.Connection, version_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, source_id, version_number, content_hash, text, char_count, "
        "external_revision_id, created_at FROM source_versions WHERE id=?",
        (version_id,),
    ).fetchone()
    return dict(row) if row else None


def get_latest_version(conn: sqlite3.Connection, source_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, source_id, version_number, content_hash, text, char_count, "
        "external_revision_id, created_at FROM source_versions "
        "WHERE source_id=? ORDER BY version_number DESC LIMIT 1",
        (source_id,),
    ).fetchone()
    return dict(row) if row else None


def list_versions(conn: sqlite3.Connection, source_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, source_id, version_number, content_hash, char_count, "
        "external_revision_id, created_at FROM source_versions "
        "WHERE source_id=? ORDER BY version_number",
        (source_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def next_version_number(conn: sqlite3.Connection, source_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(version_number), 0) + 1 AS next FROM source_versions WHERE source_id=?",
        (source_id,),
    ).fetchone()
    return row["next"]


# ---------- Chapter Boundary Sets ----------


def insert_boundary_set(conn: sqlite3.Connection, set_id: str,
                        source_version_id: str, detector_version: str,
                        manual: bool, boundaries: List[Dict[str, Any]],
                        created_at: int) -> None:
    conn.execute(
        """INSERT INTO chapter_boundary_sets
           (id, source_version_id, detector_version, manual, boundaries_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (set_id, source_version_id, detector_version, 1 if manual else 0,
         json.dumps(boundaries, ensure_ascii=False), created_at),
    )


def find_boundary_set(conn: sqlite3.Connection, source_version_id: str,
                      detector_version: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, source_version_id, detector_version, manual, boundaries_json, created_at "
        "FROM chapter_boundary_sets WHERE source_version_id=? AND detector_version=? AND manual=0",
        (source_version_id, detector_version),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "source_version_id": row["source_version_id"],
        "detector_version": row["detector_version"],
        "manual": bool(row["manual"]),
        "boundaries": json.loads(row["boundaries_json"]),
        "created_at": row["created_at"],
    }


def get_boundary_set(conn: sqlite3.Connection, set_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, source_version_id, detector_version, manual, boundaries_json, created_at "
        "FROM chapter_boundary_sets WHERE id=?",
        (set_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "source_version_id": row["source_version_id"],
        "detector_version": row["detector_version"],
        "manual": bool(row["manual"]),
        "boundaries": json.loads(row["boundaries_json"]),
        "created_at": row["created_at"],
    }


def list_boundary_sets(conn: sqlite3.Connection, source_version_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, source_version_id, detector_version, manual, boundaries_json, created_at "
        "FROM chapter_boundary_sets WHERE source_version_id=? ORDER BY manual, created_at",
        (source_version_id,),
    ).fetchall()
    return [{
        "id": r["id"],
        "source_version_id": r["source_version_id"],
        "detector_version": r["detector_version"],
        "manual": bool(r["manual"]),
        "boundaries": json.loads(r["boundaries_json"]),
        "created_at": r["created_at"],
    } for r in rows]


def get_latest_boundary_for_source(conn: sqlite3.Connection, source_id: str) -> Optional[Dict[str, Any]]:
    """Get the latest boundary set (auto or manual) for the latest version of a source."""
    row = conn.execute(
        """SELECT cbs.id, cbs.source_version_id, cbs.detector_version, cbs.manual,
                  cbs.boundaries_json, cbs.created_at
           FROM chapter_boundary_sets cbs
           JOIN source_versions sv ON sv.id = cbs.source_version_id
           WHERE sv.source_id=?
           ORDER BY sv.version_number DESC, cbs.manual DESC, cbs.created_at DESC
           LIMIT 1""",
        (source_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "source_version_id": row["source_version_id"],
        "detector_version": row["detector_version"],
        "manual": bool(row["manual"]),
        "boundaries": json.loads(row["boundaries_json"]),
        "created_at": row["created_at"],
    }
