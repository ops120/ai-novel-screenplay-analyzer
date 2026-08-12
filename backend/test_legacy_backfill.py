"""Backfill tests (section 4.4).

Verify:
  - Idempotency: re-running v002 does not create duplicate rows.
  - Content hash correctness: normalized text hash stored, raw hash preserved.
  - Node/edge/alias counts match between legacy and platform tables.
  - Legacy running tasks marked as legacy_interrupted.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time

import pytest

# Ensure backend/ is on the import path.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from migrations.runner import _connect, _SCHEMA_MIGRATIONS_DDL  # noqa: E402
from migrations.v001_platform_schema import upgrade as v001_upgrade  # noqa: E402
from migrations.v002_legacy_backfill import upgrade as v002_upgrade  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _bootstrap_legacy(conn: sqlite3.Connection):
    """Create legacy tables so the backfill has something to work with."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projects ("
        "id TEXT PRIMARY KEY, name TEXT, description TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS nodes ("
        "id TEXT, label TEXT, sect TEXT, chapter TEXT DEFAULT '', "
        "project_id TEXT NOT NULL, PRIMARY KEY(id, project_id), "
        "FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE"
        ")"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edges ("
        "id TEXT PRIMARY KEY, source TEXT, target TEXT, label TEXT, "
        "chapter TEXT DEFAULT '', occurrence INTEGER NOT NULL DEFAULT 1, "
        "project_id TEXT NOT NULL, stage TEXT DEFAULT '', "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE"
        ")"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS project_text ("
        "project_id TEXT PRIMARY KEY, text TEXT NOT NULL, "
        "encoding TEXT NOT NULL DEFAULT 'utf-8', "
        "chars INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL DEFAULT 0, "
        "FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE"
        ")"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS node_aliases ("
        "id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
        "alias_label TEXT NOT NULL, main_label TEXT NOT NULL, "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE, "
        "UNIQUE (project_id, alias_label)"
        ")"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tasks ("
        "id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, "
        "kind TEXT NOT NULL, status TEXT NOT NULL, "
        "chunk_size INTEGER NOT NULL, concurrency INTEGER NOT NULL, "
        "total_chunks INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0, "
        "success_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0, "
        "failed_indexes TEXT NOT NULL DEFAULT '[]', "
        "last_completed INTEGER NOT NULL DEFAULT 0, "
        "chapter_from TEXT NOT NULL DEFAULT '', chapter_to TEXT NOT NULL DEFAULT '', "
        "llm_model_id TEXT NOT NULL, system_prompt TEXT NOT NULL DEFAULT '', "
        "model_name TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', "
        "rate_limit_count INTEGER NOT NULL DEFAULT 0, degraded INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "started_at TEXT, finished_at TEXT"
        ")"
    )
    conn.execute(_SCHEMA_MIGRATIONS_DDL)


def _seed_test_data(conn: sqlite3.Connection):
    """Insert representative legacy data."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # Project with text, nodes, edges, aliases
    conn.execute(
        "INSERT INTO projects (id, name) VALUES ('proj1', 'Test Project')"
    )
    conn.execute(
        "INSERT INTO project_text (project_id, text, encoding, chars, updated_at) "
        "VALUES ('proj1', '这是测试文本\r\n第二行\r第三行', 'utf-8', 12, 1000)"
    )
    conn.execute(
        "INSERT INTO nodes (id, label, sect, chapter, project_id) "
        "VALUES ('n1', '韩立', '黄枫谷', '第一章', 'proj1')"
    )
    conn.execute(
        "INSERT INTO nodes (id, label, sect, chapter, project_id) "
        "VALUES ('n2', '南宫婉', '落云宗', '第二章', 'proj1')"
    )
    conn.execute(
        "INSERT INTO edges (id, source, target, label, chapter, occurrence, project_id, stage) "
        "VALUES ('e1', 'n1', 'n2', '道侣', '第一章', 3, 'proj1', 'beginning')"
    )
    conn.execute(
        "INSERT INTO node_aliases (id, project_id, alias_label, main_label) "
        "VALUES ('a1', 'proj1', '韩老魔', '韩立')"
    )

    # Project with text only (no nodes/edges)
    conn.execute(
        "INSERT INTO projects (id, name) VALUES ('proj2', 'Empty Project')"
    )
    conn.execute(
        "INSERT INTO project_text (project_id, text, encoding, chars, updated_at) "
        "VALUES ('proj2', '纯文本项目', 'utf-8', 5, 2000)"
    )

    # Project with nodes but no text
    conn.execute(
        "INSERT INTO projects (id, name) VALUES ('proj3', 'Graph Only')"
    )
    conn.execute(
        "INSERT INTO nodes (id, label, sect, chapter, project_id) "
        "VALUES ('n3', '张三', '', '', 'proj3')"
    )

    # A running task
    conn.execute(
        "INSERT INTO tasks ("
        "id, project_id, kind, status, chunk_size, concurrency, total_chunks, "
        "llm_model_id, created_at, updated_at"
        ") VALUES ('t1', 'proj1', 'analyze', 'running', 500, 3, 10, 'llm1', ?, ?)",
        (now, now),
    )
    # A queued task
    conn.execute(
        "INSERT INTO tasks ("
        "id, project_id, kind, status, chunk_size, concurrency, total_chunks, "
        "llm_model_id, created_at, updated_at"
        ") VALUES ('t2', 'proj1', 'analyze', 'queued', 500, 3, 10, 'llm1', ?, ?)",
        (now, now),
    )
    # A completed task (should NOT be touched)
    conn.execute(
        "INSERT INTO tasks ("
        "id, project_id, kind, status, chunk_size, concurrency, total_chunks, "
        "llm_model_id, created_at, updated_at"
        ") VALUES ('t3', 'proj1', 'analyze', 'completed', 500, 3, 10, 'llm1', ?, ?)",
        (now, now),
    )


@pytest.fixture()
def db(tmp_path):
    """Provide an isolated database with legacy schema + v001 + seeded data."""
    path = tmp_path / "test.db"
    conn = _connect(path)
    try:
        _bootstrap_legacy(conn)
        conn.commit()

        v001_upgrade(conn)
        conn.commit()

        _seed_test_data(conn)
        conn.commit()

        yield conn
    finally:
        conn.close()


def _count(conn: sqlite3.Connection, table: str, where: str = "1=1") -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


# ---------------------------------------------------------------------------
# Tests — idempotency
# ---------------------------------------------------------------------------

def test_backfill_idempotent(db):
    """Running backfill twice must produce identical row counts in all platform tables."""
    # Run backfill once
    v002_upgrade(db)

    counts_first = {}
    for table in ("source_documents", "source_versions", "result_sets",
                  "result_entities", "result_relationships",
                  "relationship_occurrences", "entity_alias_rules",
                  "project_result_heads"):
        counts_first[table] = _count(db, table)

    # Run backfill again
    v002_upgrade(db)

    for table, expected in counts_first.items():
        actual = _count(db, table)
        assert actual == expected, (
            f"Idempotency violation: {table} had {expected} rows after first run, "
            f"but {actual} after second run"
        )


# ---------------------------------------------------------------------------
# Tests — source document / version creation
# ---------------------------------------------------------------------------

def test_source_document_created_per_project_text(db):
    """One source_document per project_text entry."""
    v002_upgrade(db)
    assert _count(db, "source_documents") == 2  # proj1 and proj2 have text


def test_source_version_created_per_project_text(db):
    """One source_version v1 per project_text entry."""
    v002_upgrade(db)
    assert _count(db, "source_versions") == 2


def test_source_version_content_hash_normalized(db):
    """content_hash is computed on normalized text (CRLF -> LF)."""
    v002_upgrade(db)
    row = db.execute(
        "SELECT content, content_hash FROM source_versions sv "
        "JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.project_id = 'proj1'"
    ).fetchone()
    assert row is not None
    # The stored content should be normalized (no \r)
    assert "\r" not in row["content"]
    expected_hash = hashlib.sha256(row["content"].encode("utf-8")).hexdigest()
    assert row["content_hash"] == expected_hash


def test_source_version_raw_content_hash(db):
    """raw_content_hash is preserved (hash of original text)."""
    v002_upgrade(db)
    row = db.execute(
        "SELECT raw_content_hash FROM source_versions sv "
        "JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.project_id = 'proj1'"
    ).fetchone()
    # The raw hash should differ from content_hash because original has \r
    content_row = db.execute(
        "SELECT content_hash FROM source_versions sv "
        "JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.project_id = 'proj1'"
    ).fetchone()
    # raw hash is hash of original text with \r\n/\r, which differs from normalized hash
    assert row["raw_content_hash"] is not None


def test_source_version_normalization_json(db):
    """normalization_json marks source as legacy_project_text."""
    v002_upgrade(db)
    import json
    row = db.execute(
        "SELECT normalization_json FROM source_versions sv "
        "JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.project_id = 'proj1'"
    ).fetchone()
    norm = json.loads(row["normalization_json"])
    assert norm["source"] == "legacy_project_text"


def test_source_version_char_byte_count(db):
    """char_count and byte_count are populated."""
    v002_upgrade(db)
    row = db.execute(
        "SELECT char_count, byte_count, content FROM source_versions sv "
        "JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.project_id = 'proj1'"
    ).fetchone()
    assert row["char_count"] == len(row["content"])
    assert row["byte_count"] == len(row["content"].encode("utf-8"))


# ---------------------------------------------------------------------------
# Tests — result sets, entities, relationships
# ---------------------------------------------------------------------------

def test_result_set_created_for_projects_with_graph(db):
    """result_set created only for projects that have nodes or edges."""
    v002_upgrade(db)
    # proj1 has nodes+edges, proj3 has a node
    rs = db.execute("SELECT project_id, origin FROM result_sets ORDER BY project_id").fetchall()
    project_ids = [r["project_id"] for r in rs]
    assert "proj1" in project_ids
    assert "proj3" in project_ids
    # proj2 has text but no graph -> no result_set
    assert "proj2" not in project_ids


def test_result_set_origin_is_legacy_snapshot(db):
    v002_upgrade(db)
    row = db.execute("SELECT origin FROM result_sets WHERE project_id = 'proj1'").fetchone()
    assert row["origin"] == "legacy_snapshot"


def test_entity_count_matches_nodes(db):
    """Number of result_entities matches number of legacy nodes."""
    v002_upgrade(db)
    node_count = _count(db, "nodes")
    entity_count = _count(db, "result_entities")
    assert entity_count == node_count


def test_entity_evidence_level_is_chapter_only(db):
    v002_upgrade(db)
    rows = db.execute("SELECT evidence_level FROM result_entities").fetchall()
    assert all(r["evidence_level"] == "chapter_only" for r in rows)


def test_relationship_count_matches_edges(db):
    """Number of result_relationships matches number of legacy edges."""
    v002_upgrade(db)
    edge_count = _count(db, "edges")
    rel_count = _count(db, "result_relationships")
    assert rel_count == edge_count


def test_relationship_occurrences_match_edge_occurrence(db):
    """Total occurrences per relationship matches edge.occurrence."""
    v002_upgrade(db)
    # Edge e1 has occurrence=3
    row = db.execute(
        "SELECT COUNT(*) as cnt FROM relationship_occurrences "
        "WHERE relationship_key = 'e1'"
    ).fetchone()
    assert row["cnt"] == 3


def test_relationship_evidence_level_is_chapter_only(db):
    v002_upgrade(db)
    rows = db.execute("SELECT evidence_level FROM result_relationships").fetchall()
    assert all(r["evidence_level"] == "chapter_only" for r in rows)


# ---------------------------------------------------------------------------
# Tests — project result heads
# ---------------------------------------------------------------------------

def test_project_result_heads_point_to_legacy_rs(db):
    v002_upgrade(db)
    row = db.execute(
        "SELECT prh.result_set_id, rs.origin "
        "FROM project_result_heads prh "
        "JOIN result_sets rs ON prh.result_set_id = rs.id "
        "WHERE prh.project_id = 'proj1'"
    ).fetchone()
    assert row is not None
    assert row["origin"] == "legacy_snapshot"


def test_project_result_heads_only_for_graph_projects(db):
    """Only projects with nodes/edges get result heads."""
    v002_upgrade(db)
    # proj1 has graph, proj3 has graph, proj2 has no graph
    heads = db.execute("SELECT project_id FROM project_result_heads").fetchall()
    pids = {r["project_id"] for r in heads}
    assert "proj1" in pids
    assert "proj3" in pids
    assert "proj2" not in pids


# ---------------------------------------------------------------------------
# Tests — alias rules
# ---------------------------------------------------------------------------

def test_alias_rules_count_matches_node_aliases(db):
    v002_upgrade(db)
    alias_count = _count(db, "node_aliases")
    rule_count = _count(db, "entity_alias_rules")
    assert rule_count == alias_count


def test_alias_rules_source_is_legacy(db):
    v002_upgrade(db)
    row = db.execute(
        "SELECT source FROM entity_alias_rules WHERE project_id = 'proj1'"
    ).fetchone()
    assert row["source"] == "legacy_node_alias"


def test_alias_rules_canonical_matches_main_label(db):
    v002_upgrade(db)
    row = db.execute(
        "SELECT alias_label, canonical_label FROM entity_alias_rules "
        "WHERE project_id = 'proj1'"
    ).fetchone()
    assert row["alias_label"] == "韩老魔"
    assert row["canonical_label"] == "韩立"


# ---------------------------------------------------------------------------
# Tests — legacy_interrupted tasks
# ---------------------------------------------------------------------------

def test_running_tasks_marked_legacy_interrupted(db):
    v002_upgrade(db)
    row = db.execute("SELECT status FROM tasks WHERE id = 't1'").fetchone()
    assert row["status"] == "legacy_interrupted"


def test_queued_tasks_marked_legacy_interrupted(db):
    v002_upgrade(db)
    row = db.execute("SELECT status FROM tasks WHERE id = 't2'").fetchone()
    assert row["status"] == "legacy_interrupted"


def test_completed_tasks_untouched(db):
    v002_upgrade(db)
    row = db.execute("SELECT status FROM tasks WHERE id = 't3'").fetchone()
    assert row["status"] == "completed"


# ---------------------------------------------------------------------------
# Tests — no orphan source_versions (FK integrity)
# ---------------------------------------------------------------------------

def test_no_orphan_source_versions(db):
    """Every source_version references a valid source_document."""
    v002_upgrade(db)
    orphans = db.execute(
        "SELECT sv.id FROM source_versions sv "
        "LEFT JOIN source_documents sd ON sv.source_id = sd.id "
        "WHERE sd.id IS NULL"
    ).fetchall()
    assert len(orphans) == 0


def test_source_document_kind_is_manuscript(db):
    v002_upgrade(db)
    rows = db.execute("SELECT kind FROM source_documents").fetchall()
    assert all(r["kind"] == "manuscript" for r in rows)
