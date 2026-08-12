"""Chapter detection and boundary management.

Uses the same regex patterns as main._detect_chapter_ranges but stores
results as immutable boundary sets keyed by (source_version_id, detector_version).
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from repositories import sources as repo


# ---------- Chapter detection (ported from main.py) ----------

_ZH_NUM = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]

_CHAPTER_PATTERNS = [
    r"^[^\n]{0,30}?第([零〇一二三四五六七八九十百千]+)章[ 　 ]*([^\n\r]{0,30})",
    r"^[^\n]{0,30}?第([零〇一二三四五六七八九十百千]+)回[ 　 ]*([^\n\r]{0,30})",
    r"^[^\n]{0,30}?(序章|序言)[ 　 ]*([^\n\r]{0,30})?",
    r"^[^\n]{0,30}?序[ 　 ]*([^\n\r]{0,30})?",
    r"^[^\n]{0,30}?(楔子|引子|终章)[ 　 ]*([^\n\r]{0,30})?",
]


def _normalize_num(zh: str) -> str:
    if not zh:
        return zh
    if zh in ("零", "〇"):
        return "一"
    return zh


def _format_chapter(match_text: str, group1: str, group2: Optional[str]) -> str:
    m = re.search(r"第([零〇一二三四五六七八九十百千]+)([章回])", match_text)
    if m:
        num = _normalize_num(m.group(1))
        tag = m.group(2)
        title = match_text[m.end():].strip()
        return f"第{num}{tag} {title}" if title else f"第{num}{tag}"
    body = re.sub(r"^[^\n]{0,30}?", "", match_text)
    if body.startswith("序"):
        if body.startswith(("序章", "序言")):
            tag = body[:2]
        else:
            tag = "序"
        title = body[len(tag):].strip()
        return f"{tag} {title}" if title else tag
    tag = body[:2]
    title = (group1 or "").strip()
    return f"{tag} {title}" if title else tag


def detect_chapter_ranges(text: str) -> List[Dict[str, Any]]:
    """Detect chapter boundaries from text. Returns [{chapter, start}]."""
    if not isinstance(text, str) or not text:
        return []
    matches = []
    for pattern in _CHAPTER_PATTERNS:
        regex = re.compile(pattern, re.MULTILINE)
        for m in regex.finditer(text):
            chapter = _format_chapter(
                m.group(0), m.group(1),
                m.group(2) if m.lastindex and m.lastindex >= 2 else None,
            )
            chapter = re.sub(r"\s+", " ", chapter).strip()
            if not chapter:
                continue
            matches.append({"chapter": chapter, "start": m.start()})
    if not matches:
        return []
    matches.sort(key=lambda x: x["start"])
    dedup = []
    for m in matches:
        if not dedup or m["start"] > dedup[-1]["start"]:
            dedup.append(m)
    return dedup


def _ranges_to_boundaries(ranges: List[Dict[str, Any]], text_len: int) -> List[Dict[str, Any]]:
    """Convert [{chapter, start}] to [{chapter, start_offset, end_offset}]."""
    if not ranges:
        return []
    boundaries = []
    for i, r in enumerate(ranges):
        start = r["start"]
        end = ranges[i + 1]["start"] if i + 1 < len(ranges) else text_len
        boundaries.append({
            "chapter": r["chapter"],
            "start_offset": start,
            "end_offset": end,
        })
    return boundaries


# ---------- Service ----------


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def _now_ms() -> int:
    return int(time.time() * 1000)


def run_chapter_detection(conn, source_id: str, version_id: str,
                          detector_version: str = "v1") -> Dict[str, Any]:
    """Run chapter detection on a source version. Results cached by (version_id, detector_version).

    Returns boundary set info with boundaries list.
    """
    # Validate source exists
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })

    # Validate version exists and belongs to source
    ver = repo.get_version(conn, version_id)
    if not ver or ver["source_id"] != source_id:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "version_not_found",
            "message": f"Version {version_id!r} not found for source {source_id!r}",
        })

    # Check cache
    cached = repo.find_boundary_set(conn, version_id, detector_version)
    if cached:
        return {
            "boundary_set_id": cached["id"],
            "source_version_id": version_id,
            "detector_version": detector_version,
            "boundaries": cached["boundaries"],
            "cached": True,
        }

    # Run detection
    text = ver["text"]
    ranges = detect_chapter_ranges(text)
    boundaries = _ranges_to_boundaries(ranges, len(text))

    # Store
    set_id = _new_id("bset")
    now = _now_ms()
    repo.insert_boundary_set(conn, set_id, version_id, detector_version,
                             False, boundaries, now)
    conn.commit()

    return {
        "boundary_set_id": set_id,
        "source_version_id": version_id,
        "detector_version": detector_version,
        "boundaries": boundaries,
        "cached": False,
    }


def create_manual_boundaries(conn, source_id: str, version_id: str,
                             boundaries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Create a manual boundary set. Always creates a new set (never overwrites)."""
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })

    ver = repo.get_version(conn, version_id)
    if not ver or ver["source_id"] != source_id:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "version_not_found",
            "message": f"Version {version_id!r} not found for source {source_id!r}",
        })

    set_id = _new_id("bset")
    now = _now_ms()
    repo.insert_boundary_set(conn, set_id, version_id, "manual",
                             True, boundaries, now)
    conn.commit()

    return {
        "id": set_id,
        "source_version_id": version_id,
        "detector_version": "manual",
        "manual": True,
        "boundaries": boundaries,
        "created_at": str(now),
    }


def list_boundary_sets(conn, source_id: str, version_id: str) -> List[Dict[str, Any]]:
    src = repo.get_source(conn, source_id)
    if not src:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "source_not_found",
            "message": f"Source {source_id!r} not found",
        })

    ver = repo.get_version(conn, version_id)
    if not ver or ver["source_id"] != source_id:
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "version_not_found",
            "message": f"Version {version_id!r} not found for source {source_id!r}",
        })

    sets = repo.list_boundary_sets(conn, version_id)
    for s in sets:
        s["created_at"] = str(s["created_at"])
    return sets


def get_boundaries_for_project(conn, project_id: str) -> List[Dict[str, Any]]:
    """Get chapter boundaries for a project's latest source version.

    Falls back to project_text detection if no source versions exist.
    """
    sources = repo.list_sources_for_project(conn, project_id)
    if sources:
        for src in reversed(sources):  # latest source first
            boundary = repo.get_latest_boundary_for_source(conn, src["id"])
            if boundary:
                return boundary["boundaries"]
            # Try latest version text
            ver = repo.get_latest_version(conn, src["id"])
            if ver:
                ranges = detect_chapter_ranges(ver["text"])
                return _ranges_to_boundaries(ranges, len(ver["text"]))

    # Fallback to project_text
    row = conn.execute(
        "SELECT text FROM project_text WHERE project_id=?", (project_id,)
    ).fetchone()
    if row and row["text"]:
        ranges = detect_chapter_ranges(row["text"])
        return _ranges_to_boundaries(ranges, len(row["text"]))

    return []
