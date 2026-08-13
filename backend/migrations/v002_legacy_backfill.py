"""v002 — Backfill legacy data into platform tables (section 4.4).

Idempotent: all generated IDs are deterministic hashes of legacy primary keys,
so re-running this migration produces zero additional rows.

Backfill steps:
  1. project_text -> source_document (kind=manuscript) + source_version v1
  2. projects with nodes/edges -> result_set v1 (origin=legacy_snapshot)
  3. nodes -> result_entities (evidence_level=chapter_only)
  4. edges -> result_relationships + relationship_occurrences
  5. project_result_heads -> point to legacy ResultSet
  6. node_aliases -> entity_alias_rules (source=legacy_node_alias)
  7. Running tasks -> legacy_interrupted
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time


# ---------------------------------------------------------------------------
# Stable ID generation
# ---------------------------------------------------------------------------

def _stable_id(type_tag: str, *parts: str) -> str:
    """sha256(type_tag + ':' + ':'.join(parts)) truncated to 40 hex chars."""
    payload = type_tag + ":" + ":".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:40]


def _content_hash(text: str) -> str:
    """SHA-256 of normalized text (line endings already \\n)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# Backfill helpers
# ---------------------------------------------------------------------------

def _normalize_newlines(text: str) -> str:
    """Normalize CRLF/CR to LF (spec: 换行统一为 \\n)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _backfill_sources(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Backfill source_documents + source_versions from project_text.

    Returns {project_id: (source_doc_id, source_version_id)}.
    """
    rows = conn.execute(
        "SELECT project_id, text, encoding FROM project_text"
    ).fetchall()

    mapping: dict[str, tuple[str, str]] = {}
    now = _now_iso()

    for row in rows:
        pid = row["project_id"]
        raw_text = row["text"]
        encoding = row["encoding"] or "utf-8"

        norm_text = _normalize_newlines(raw_text)
        norm_hash = _content_hash(norm_text)
        raw_hash = _content_hash(raw_text)

        src_id = _stable_id("source_document", pid)
        sv_id = _stable_id("source_version", pid)

        # source_document (idempotent)
        conn.execute(
            "INSERT OR IGNORE INTO source_documents "
            "(id, project_id, kind, title, created_at) "
            "VALUES (?, ?, 'manuscript', '', ?)",
            (src_id, pid, now),
        )

        # source_version v1 (idempotent)
        char_count = len(norm_text)
        byte_count = len(norm_text.encode("utf-8"))
        normalization = json.dumps({
            "source": "legacy_project_text",
            "original_encoding": encoding,
        }, ensure_ascii=False)

        conn.execute(
            "INSERT OR IGNORE INTO source_versions "
            "(id, source_id, version_no, content, content_hash, "
            " raw_content_hash, normalization_json, char_count, byte_count, created_at) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
            (sv_id, src_id, norm_text, norm_hash, raw_hash,
             normalization, char_count, byte_count, now),
        )

        mapping[pid] = (src_id, sv_id)

    return mapping


def _backfill_result_sets(conn: sqlite3.Connection) -> dict[str, str]:
    """Backfill result_sets for projects that have nodes or edges.

    Returns {project_id: result_set_id}.
    """
    # Find projects with at least one node or edge
    project_ids = set()
    for row in conn.execute(
        "SELECT DISTINCT project_id FROM nodes "
        "UNION "
        "SELECT DISTINCT project_id FROM edges"
    ).fetchall():
        project_ids.add(row["project_id"])

    now = _now_iso()
    mapping: dict[str, str] = {}

    for pid in project_ids:
        rs_id = _stable_id("result_set", pid)
        conn.execute(
            "INSERT OR IGNORE INTO result_sets "
            "(id, project_id, version_no, origin, created_at) "
            "VALUES (?, ?, 1, 'legacy_snapshot', ?)",
            (rs_id, pid, now),
        )
        mapping[pid] = rs_id

    return mapping


def _backfill_entities(
    conn: sqlite3.Connection,
    result_set_map: dict[str, str],
) -> int:
    """Backfill result_entities from nodes. Returns count inserted."""
    count = 0
    for row in conn.execute("SELECT id, label, sect, chapter, project_id FROM nodes").fetchall():
        pid = row["project_id"]
        rs_id = result_set_map.get(pid)
        if rs_id is None:
            continue
        node_id = row["id"]
        conn.execute(
            "INSERT OR IGNORE INTO result_entities "
            "(result_set_id, entity_key, name, type, sect, first_chapter, evidence_level) "
            "VALUES (?, ?, ?, ?, ?, ?, 'chapter_only')",
            (rs_id, node_id, row["label"], "", row["sect"] or "", row["chapter"] or ""),
        )
        count += 1
    return count


def _backfill_relationships(
    conn: sqlite3.Connection,
    result_set_map: dict[str, str],
) -> int:
    """Backfill result_relationships + relationship_occurrences from edges.

    Returns count of relationships inserted.
    """
    count = 0
    for row in conn.execute(
        "SELECT id, source, target, label, chapter, occurrence, project_id, stage FROM edges"
    ).fetchall():
        pid = row["project_id"]
        rs_id = result_set_map.get(pid)
        if rs_id is None:
            continue

        edge_id = row["id"]
        rel_key = edge_id  # Use the old edge ID as relationship_key

        # Determine direction
        src, tgt = row["source"], row["target"]
        direction = "directed" if src <= tgt else "undirected"
        # Canonicalize: keep source < target for consistency
        if src > tgt:
            src, tgt = tgt, src

        conn.execute(
            "INSERT OR IGNORE INTO result_relationships "
            "(result_set_id, relationship_key, source_key, target_key, "
            " raw_label, normalized_type, direction, evidence_level) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'chapter_only')",
            (rs_id, rel_key, src, tgt, row["label"] or "", row["label"] or "", direction),
        )
        count += 1

        # Relationship occurrences
        occurrence_count = max(1, row["occurrence"] or 1)
        for ordinal in range(1, occurrence_count + 1):
            conn.execute(
                "INSERT OR IGNORE INTO relationship_occurrences "
                "(result_set_id, relationship_key, ordinal, chapter, stage) "
                "VALUES (?, ?, ?, ?, ?)",
                (rs_id, rel_key, ordinal, row["chapter"] or "", row["stage"] or ""),
            )

    return count


def _backfill_result_heads(
    conn: sqlite3.Connection,
    result_set_map: dict[str, str],
) -> int:
    """Backfill project_result_heads. Returns count."""
    count = 0
    now = _now_iso()
    for pid, rs_id in result_set_map.items():
        conn.execute(
            "INSERT OR IGNORE INTO project_result_heads "
            "(project_id, result_set_id, updated_at) "
            "VALUES (?, ?, ?)",
            (pid, rs_id, now),
        )
        count += 1
    return count


def _backfill_alias_rules(conn: sqlite3.Connection) -> int:
    """Backfill entity_alias_rules from node_aliases. Returns count."""
    count = 0
    now = _now_iso()
    for row in conn.execute(
        "SELECT id, project_id, alias_label, main_label FROM node_aliases"
    ).fetchall():
        rule_id = _stable_id("entity_alias_rule", row["id"])
        conn.execute(
            "INSERT OR IGNORE INTO entity_alias_rules "
            "(id, project_id, alias_label, canonical_label, source, created_at) "
            "VALUES (?, ?, ?, ?, 'legacy_node_alias', ?)",
            (rule_id, row["project_id"], row["alias_label"], row["main_label"], now),
        )
        count += 1
    return count


def _mark_legacy_interrupted(conn: sqlite3.Connection) -> int:
    """Mark queued/running/paused tasks as legacy_interrupted. Returns count."""
    cursor = conn.execute(
        "UPDATE tasks SET status = 'legacy_interrupted', updated_at = ? "
        "WHERE status IN ('queued', 'running', 'paused')",
        (_now_iso(),),
    )
    return cursor.rowcount


# ---------------------------------------------------------------------------
# Main upgrade
# ---------------------------------------------------------------------------

def upgrade(conn: sqlite3.Connection) -> None:
    # Step 1: source_documents + source_versions from project_text
    _backfill_sources(conn)

    # Step 2: result_sets for projects with nodes/edges
    rs_map = _backfill_result_sets(conn)

    # Step 3: result_entities from nodes
    _backfill_entities(conn, rs_map)

    # Step 4: result_relationships + relationship_occurrences from edges
    _backfill_relationships(conn, rs_map)

    # Step 5: project_result_heads
    _backfill_result_heads(conn, rs_map)

    # Step 6: entity_alias_rules from node_aliases
    _backfill_alias_rules(conn)

    # Step 7: legacy_interrupted tasks
    _mark_legacy_interrupted(conn)
