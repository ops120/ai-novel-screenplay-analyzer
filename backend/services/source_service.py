"""Source version management: CRLF normalization, content-hash dedup."""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

from repositories import sources as repo


def _normalize_crlf(text: str) -> str:
    """Normalize CRLF and CR to LF, strip trailing whitespace per line."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def _content_hash(text: str) -> str:
    """SHA-256 of UTF-8 encoded normalized text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def _now_ms() -> int:
    return int(time.time() * 1000)


def create_source(conn, project_id: str, name: str = "untitled") -> Dict[str, Any]:
    """Create a new source linked to a project."""
    # Validate project exists
    row = conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "project_not_found",
            "message": f"Project {project_id!r} not found",
        })
    source_id = _new_id("src")
    now = _now_ms()
    repo.insert_source(conn, source_id, project_id, name, now)
    return {"id": source_id, "project_id": project_id, "name": name, "created_at": str(now)}


def create_source_and_version(conn, project_id: str, text: str) -> Dict[str, Any]:
    """Bridge: create a source + first version from legacy PUT /text.

    If a source already exists for this project, reuse it. If the same
    content hash already exists, the version is deduplicated.
    """
    # Check if a source already exists for this project
    existing = repo.list_sources_for_project(conn, project_id)
    if existing:
        source_id = existing[0]["id"]
    else:
        source_id = _new_id("src")
        now = _now_ms()
        repo.insert_source(conn, source_id, project_id, "project_text", now)

    # Create version (with dedup)
    ver, dedup = create_version(conn, source_id, text)
    return {"source_id": source_id, "version": ver, "deduplicated": dedup}


def get_source(conn, source_id: str) -> Dict[str, Any]:
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })
    src["created_at"] = str(src["created_at"])
    return src


def list_sources(conn, project_id: str):
    rows = repo.list_sources_for_project(conn, project_id)
    for r in rows:
        r["created_at"] = str(r["created_at"])
    return rows


def create_version(conn, source_id: str, text: str,
                   external_revision_id: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    """Create a new immutable version. Returns (version_dict, is_deduplicated).

    Same source + same content hash -> return existing version with deduplicated=True.
    """
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })

    normalized = _normalize_crlf(text)
    c_hash = _content_hash(normalized)

    # Dedup check
    existing = repo.find_version_by_hash(conn, source_id, c_hash)
    if existing:
        existing["created_at"] = str(existing["created_at"])
        existing["deduplicated"] = True
        return existing, True

    # Check external_revision_id uniqueness
    if external_revision_id:
        # Check across all versions of this source
        versions = repo.list_versions(conn, source_id)
        for v in versions:
            if v.get("external_revision_id") == external_revision_id:
                raise HTTPException(status_code=409, detail={
                    "status": "error", "error": "duplicate_external_revision_id",
                    "message": f"external_revision_id {external_revision_id!r} already exists for this source",
                })

    version_number = repo.next_version_number(conn, source_id)
    version_id = _new_id("ver")
    char_count = len(normalized)
    now = _now_ms()

    repo.insert_version(conn, version_id, source_id, version_number, c_hash,
                        normalized, char_count, external_revision_id, now)
    conn.commit()

    return {
        "id": version_id,
        "source_id": source_id,
        "version_number": version_number,
        "content_hash": c_hash,
        "char_count": char_count,
        "external_revision_id": external_revision_id,
        "deduplicated": False,
        "created_at": str(now),
    }, False


def get_version(conn, version_id: str) -> Dict[str, Any]:
    ver = repo.get_version(conn, version_id)
    if not ver:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "version_not_found",
            "message": f"Version {version_id!r} not found",
        })
    ver["created_at"] = str(ver["created_at"])
    return ver


def get_version_content(conn, version_id: str) -> Dict[str, Any]:
    ver = repo.get_version(conn, version_id)
    if not ver:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "version_not_found",
            "message": f"Version {version_id!r} not found",
        })
    return {
        "source_id": ver["source_id"],
        "version_id": ver["id"],
        "version_number": ver["version_number"],
        "text": ver["text"],
        "content_hash": ver["content_hash"],
        "char_count": ver["char_count"],
    }


def list_versions(conn, source_id: str):
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })
    rows = repo.list_versions(conn, source_id)
    for r in rows:
        r["created_at"] = str(r["created_at"])
        r["deduplicated"] = False
    return rows


def get_latest_version_text(conn, source_id: str) -> Optional[str]:
    """Return normalized text of the latest version, or None."""
    ver = repo.get_latest_version(conn, source_id)
    if not ver:
        return None
    return ver["text"]
