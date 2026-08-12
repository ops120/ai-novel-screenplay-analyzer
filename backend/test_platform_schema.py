"""Field-level schema tests for the platform tables (section 4.2).

Tests assert that every table, column, UNIQUE constraint, index, and FK
declared in the spec actually exists and behaves correctly.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

import pytest

# Ensure backend/ is on the import path.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Import the existing init_db to bootstrap legacy tables, then run v001.
import main  # noqa: E402  — sets up legacy schema on import
from migrations.runner import _connect, _SCHEMA_MIGRATIONS_DDL  # noqa: E402
from migrations.v001_platform_schema import upgrade as v001_upgrade  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def db(tmp_path):
    """Provide an isolated SQLite database with legacy schema + v001 applied."""
    path = tmp_path / "test.db"
    conn = _connect(path)
    try:
        # Bootstrap legacy tables (projects, nodes, edges, llm_models, etc.)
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
            "CREATE TABLE IF NOT EXISTS llm_models ("
            "id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL, "
            "api_key TEXT NOT NULL, base_url TEXT NOT NULL, model_id TEXT NOT NULL, "
            "is_default INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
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
        conn.commit()

        # Apply v001
        v001_upgrade(conn)
        conn.commit()

        yield conn
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    """Return {column_name: column_type} for a table."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r["name"]: r["type"] for r in rows}


def _table_names(conn: sqlite3.Connection) -> set[str]:
    """Return set of all user-table names."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {r["name"] for r in rows}


def _index_names(conn: sqlite3.Connection) -> set[str]:
    """Return set of all user-index names."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
    ).fetchall()
    return {r["name"] for r in rows}


# ---------------------------------------------------------------------------
# Tests — table existence
# ---------------------------------------------------------------------------

_EXPECTED_TABLES = [
    "schema_migrations",
    "api_clients",
    "pairing_codes",
    "source_documents",
    "source_versions",
    "chapter_boundary_sets",
    "chapter_boundaries",
    "analysis_jobs",
    "analysis_job_sources",
    "analysis_job_chunks",
    "analysis_draft_entities",
    "analysis_draft_relationships",
    "result_sets",
    "result_entities",
    "result_relationships",
    "relationship_occurrences",
    "evidence_spans",
    "entity_alias_rules",
    "project_result_heads",
    "idempotency_records",
    "event_log",
    "audit_log",
    "upload_sessions",
    "operation_jobs",
]


@pytest.mark.parametrize("table", _EXPECTED_TABLES)
def test_table_exists(db, table):
    assert table in _table_names(db), f"Table {table!r} not created"


# ---------------------------------------------------------------------------
# Tests — projects extended columns (section 4.1)
# ---------------------------------------------------------------------------

def test_projects_has_external_ref(db):
    cols = _table_columns(db, "projects")
    assert "external_ref" in cols


def test_projects_has_archived_at(db):
    cols = _table_columns(db, "projects")
    assert "archived_at" in cols


def test_projects_has_revision(db):
    cols = _table_columns(db, "projects")
    assert "revision" in cols


def test_projects_has_created_at(db):
    cols = _table_columns(db, "projects")
    assert "created_at" in cols


def test_projects_has_updated_at(db):
    cols = _table_columns(db, "projects")
    assert "updated_at" in cols


# ---------------------------------------------------------------------------
# Tests — column presence for key tables
# ---------------------------------------------------------------------------

def test_source_documents_columns(db):
    cols = _table_columns(db, "source_documents")
    for c in ("id", "project_id", "kind", "title", "external_ref", "created_at", "archived_at"):
        assert c in cols, f"source_documents missing column {c}"


def test_source_versions_columns(db):
    cols = _table_columns(db, "source_versions")
    for c in ("id", "source_id", "version_no", "content", "content_hash",
              "raw_content_hash", "external_revision_id", "normalization_json",
              "char_count", "byte_count", "created_at"):
        assert c in cols, f"source_versions missing column {c}"


def test_analysis_jobs_columns(db):
    cols = _table_columns(db, "analysis_jobs")
    for c in ("id", "project_id", "status", "stage", "model_id",
              "total_chunks", "completed_chunks", "created_at", "updated_at"):
        assert c in cols, f"analysis_jobs missing column {c}"


def test_result_sets_columns(db):
    cols = _table_columns(db, "result_sets")
    for c in ("id", "project_id", "job_id", "version_no", "origin",
              "input_hash", "profile", "created_at"):
        assert c in cols, f"result_sets missing column {c}"


def test_result_entities_columns(db):
    cols = _table_columns(db, "result_entities")
    for c in ("result_set_id", "entity_key", "name", "type", "sect",
              "first_chapter", "confidence", "evidence_level"):
        assert c in cols, f"result_entities missing column {c}"


def test_result_relationships_columns(db):
    cols = _table_columns(db, "result_relationships")
    for c in ("result_set_id", "relationship_key", "source_key", "target_key",
              "raw_label", "normalized_type", "direction", "confidence", "evidence_level"):
        assert c in cols, f"result_relationships missing column {c}"


def test_relationship_occurrences_columns(db):
    cols = _table_columns(db, "relationship_occurrences")
    for c in ("result_set_id", "relationship_key", "ordinal", "chapter",
              "stage", "evidence_id"):
        assert c in cols, f"relationship_occurrences missing column {c}"


def test_evidence_spans_columns(db):
    cols = _table_columns(db, "evidence_spans")
    for c in ("id", "result_set_id", "source_version_id", "subject_type",
              "subject_key", "chapter", "start_offset", "end_offset",
              "quote_hash", "granularity"):
        assert c in cols, f"evidence_spans missing column {c}"


def test_entity_alias_rules_columns(db):
    cols = _table_columns(db, "entity_alias_rules")
    for c in ("id", "project_id", "alias_label", "canonical_label",
              "source", "created_at", "archived_at"):
        assert c in cols, f"entity_alias_rules missing column {c}"


def test_project_result_heads_columns(db):
    cols = _table_columns(db, "project_result_heads")
    for c in ("project_id", "result_set_id", "updated_at"):
        assert c in cols, f"project_result_heads missing column {c}"


def test_operation_jobs_columns(db):
    cols = _table_columns(db, "operation_jobs")
    for c in ("id", "project_id", "kind", "status", "options_json",
              "progress_json", "worker_id", "created_at", "updated_at"):
        assert c in cols, f"operation_jobs missing column {c}"


# ---------------------------------------------------------------------------
# Tests — UNIQUE constraints
# ---------------------------------------------------------------------------

def test_source_versions_unique_source_version_no(db):
    """UNIQUE(source_id, version_no) — duplicate version_no rejected."""
    db.execute(
        "INSERT INTO projects (id, name) VALUES ('p1', 'test')"
    )
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no, content_hash) "
        "VALUES ('sv1', 'sd1', 1, 'hash1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO source_versions (id, source_id, version_no, content_hash) "
            "VALUES ('sv2', 'sd1', 1, 'hash2')"
        )


def test_source_versions_unique_source_content_hash(db):
    """UNIQUE(source_id, content_hash) — duplicate hash rejected."""
    db.execute(
        "INSERT INTO projects (id, name) VALUES ('p1', 'test')"
    )
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no, content_hash) "
        "VALUES ('sv1', 'sd1', 1, 'abc123')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO source_versions (id, source_id, version_no, content_hash) "
            "VALUES ('sv2', 'sd1', 2, 'abc123')"
        )


def test_source_versions_ext_rev_nullable_unique(db):
    """UNIQUE(source_id, external_revision_id) — NULL values can repeat."""
    db.execute(
        "INSERT INTO projects (id, name) VALUES ('p1', 'test')"
    )
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    # Two rows with NULL external_revision_id — should succeed
    # (provide distinct content_hash to avoid UNIQUE(source_id, content_hash) conflict)
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no, content_hash, external_revision_id) "
        "VALUES ('sv1', 'sd1', 1, 'hash_a', NULL)"
    )
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no, content_hash, external_revision_id) "
        "VALUES ('sv2', 'sd1', 2, 'hash_b', NULL)"
    )
    # Two rows with same non-NULL external_revision_id — should fail
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no, content_hash, external_revision_id) "
        "VALUES ('sv3', 'sd1', 3, 'hash_c', 'ext1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO source_versions (id, source_id, version_no, content_hash, external_revision_id) "
            "VALUES ('sv4', 'sd1', 4, 'hash_d', 'ext1')"
        )


def test_result_sets_unique_project_version(db):
    """UNIQUE(project_id, version_no) on result_sets."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no) VALUES ('rs1', 'p1', 1)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO result_sets (id, project_id, version_no) VALUES ('rs2', 'p1', 1)"
        )


def test_result_sets_job_id_nullable_unique(db):
    """job_id UNIQUE allows multiple NULLs (legacy snapshots)."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no, job_id) VALUES ('rs1', 'p1', 1, NULL)"
    )
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no, job_id) VALUES ('rs2', 'p1', 2, NULL)"
    )
    # Non-NULL duplicate should fail
    db.execute(
        "INSERT INTO analysis_jobs (id, project_id) VALUES ('j1', 'p1')"
    )
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no, job_id) VALUES ('rs3', 'p1', 3, 'j1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO result_sets (id, project_id, version_no, job_id) VALUES ('rs4', 'p1', 4, 'j1')"
        )


def test_chapter_boundaries_offset_check(db):
    """CHECK(start_offset >= 0 AND end_offset >= start_offset)."""
    db.execute(
        "INSERT INTO projects (id, name) VALUES ('p1', 'test')"
    )
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no) VALUES ('sv1', 'sd1', 1)"
    )
    db.execute(
        "INSERT INTO chapter_boundary_sets (id, source_version_id) VALUES ('cbs1', 'sv1')"
    )
    # Negative start_offset
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO chapter_boundaries (set_id, ordinal, start_offset, end_offset) "
            "VALUES ('cbs1', 1, -1, 10)"
        )
    # end_offset < start_offset
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO chapter_boundaries (set_id, ordinal, start_offset, end_offset) "
            "VALUES ('cbs1', 2, 10, 5)"
        )


def test_evidence_spans_offset_check(db):
    """CHECK(start_offset >= 0 AND end_offset >= start_offset) on evidence_spans."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    db.execute(
        "INSERT INTO source_versions (id, source_id, version_no) VALUES ('sv1', 'sd1', 1)"
    )
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no) VALUES ('rs1', 'p1', 1)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO evidence_spans "
            "(id, result_set_id, source_version_id, start_offset, end_offset) "
            "VALUES ('es1', 'rs1', 'sv1', -1, 10)"
        )


def test_entity_alias_rules_active_unique(db):
    """idx_active_alias_rule: UNIQUE(project_id, alias_label) WHERE archived_at IS NULL."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO entity_alias_rules (id, project_id, alias_label, canonical_label) "
        "VALUES ('r1', 'p1', 'alias1', 'main1')"
    )
    # Same alias, same project, archived_at IS NULL -> duplicate
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO entity_alias_rules (id, project_id, alias_label, canonical_label) "
            "VALUES ('r2', 'p1', 'alias1', 'main2')"
        )
    # After archiving the first, the second should succeed
    db.execute(
        "UPDATE entity_alias_rules SET archived_at = '2026-01-01' WHERE id = 'r1'"
    )
    db.execute(
        "INSERT INTO entity_alias_rules (id, project_id, alias_label, canonical_label) "
        "VALUES ('r3', 'p1', 'alias1', 'main3')"
    )


def test_projects_external_ref_partial_unique(db):
    """idx_projects_external_ref: UNIQUE(external_ref) WHERE external_ref IS NOT NULL."""
    db.execute("INSERT INTO projects (id, name, external_ref) VALUES ('p1', 'a', 'ext1')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO projects (id, name, external_ref) VALUES ('p2', 'b', 'ext1')")
    # NULL external_ref should be fine
    db.execute("INSERT INTO projects (id, name) VALUES ('p3', 'c')")


# ---------------------------------------------------------------------------
# Tests — foreign keys
# ---------------------------------------------------------------------------

def test_source_documents_fk_project(db):
    """source_documents.project_id must reference an existing project."""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO source_documents (id, project_id, kind) "
            "VALUES ('sd1', 'nonexistent', 'manuscript')"
        )


def test_source_versions_fk_source(db):
    """source_versions.source_id must reference an existing source_document."""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO source_versions (id, source_id, version_no) "
            "VALUES ('sv1', 'nonexistent', 1)"
        )


def test_result_entities_cascade_on_result_set_delete(db):
    """result_entities cascade-deleted when parent result_set is deleted."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO result_sets (id, project_id, version_no) VALUES ('rs1', 'p1', 1)"
    )
    db.execute(
        "INSERT INTO result_entities (result_set_id, entity_key, name) "
        "VALUES ('rs1', 'e1', 'Test')"
    )
    db.execute("DELETE FROM result_sets WHERE id = 'rs1'")
    assert db.execute(
        "SELECT COUNT(*) FROM result_entities WHERE result_set_id = 'rs1'"
    ).fetchone()[0] == 0


def test_source_documents_restrict_on_project_delete(db):
    """source_documents uses ON DELETE RESTRICT for projects."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    db.execute(
        "INSERT INTO source_documents (id, project_id, kind) VALUES ('sd1', 'p1', 'manuscript')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM projects WHERE id = 'p1'")


# ---------------------------------------------------------------------------
# Tests — status CHECK constraint
# ---------------------------------------------------------------------------

def test_analysis_jobs_status_check(db):
    """analysis_jobs rejects invalid status values."""
    db.execute("INSERT INTO projects (id, name) VALUES ('p1', 'test')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO analysis_jobs (id, project_id, status) "
            "VALUES ('j1', 'p1', 'invalid_status')"
        )
    # Valid status should work
    db.execute(
        "INSERT INTO analysis_jobs (id, project_id, status) "
        "VALUES ('j1', 'p1', 'legacy_interrupted')"
    )


def test_operation_jobs_status_check(db):
    """operation_jobs rejects invalid status values."""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO operation_jobs (id, status) VALUES ('oj1', 'invalid_status')"
        )
    db.execute(
        "INSERT INTO operation_jobs (id, status) VALUES ('oj1', 'queued')"
    )


# ---------------------------------------------------------------------------
# Tests — indexes exist
# ---------------------------------------------------------------------------

_EXPECTED_INDEXES = [
    "idx_projects_external_ref",
    "idx_sources_project_external_ref",
    "idx_sv_source_version",
    "idx_sv_source_hash",
    "idx_sv_source_ext_rev",
    "idx_jobs_project_external_ref",
    "idx_rs_project_version",
    "idx_rs_job",
    "idx_active_alias_rule",
]


@pytest.mark.parametrize("index", _EXPECTED_INDEXES)
def test_index_exists(db, index):
    names = _index_names(db)
    assert index in names, f"Index {index!r} not found"
