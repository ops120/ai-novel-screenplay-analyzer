"""v001 — Create all platform tables from section 4.2 of the migration spec.

Also adds five compatibility columns to the legacy ``projects`` table.

This migration only creates DDL; data backfill is in v002.
"""

from __future__ import annotations

import sqlite3


# Status CHECK constraint shared by analysis_jobs and operation_jobs.
_STATUS_CHECK = (
    "CHECK(status IN ("
    "'queued','running','pausing','paused',"
    "'succeeded','partial','failed','cancelled','legacy_interrupted'"
    "))"
)


def upgrade(conn: sqlite3.Connection) -> None:  # pragma: no cover — called by runner
    # ------------------------------------------------------------------
    # 1. Extend legacy projects table with 5 new columns (section 4.1)
    # ------------------------------------------------------------------
    _add_column_if_missing(conn, "projects", "external_ref", "TEXT")
    _add_column_if_missing(conn, "projects", "archived_at", "TEXT")
    _add_column_if_missing(conn, "projects", "revision", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "projects", "created_at", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "projects", "updated_at", "TEXT NOT NULL DEFAULT ''")

    # Conditional unique index on projects.external_ref
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_external_ref "
        "ON projects(external_ref) WHERE external_ref IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # 2. schema_migrations  (runner creates it too, but be safe)
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "  version    INTEGER PRIMARY KEY,"
        "  checksum   TEXT    NOT NULL,"
        "  applied_at TEXT    NOT NULL"
        ")"
    )

    # ------------------------------------------------------------------
    # 3. api_clients
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS api_clients ("
        "  id           TEXT PRIMARY KEY,"
        "  name         TEXT NOT NULL DEFAULT '',"
        "  token_hash   TEXT NOT NULL DEFAULT '',"
        "  scopes_json  TEXT NOT NULL DEFAULT '[]',"
        "  origin       TEXT NOT NULL DEFAULT '',"
        "  created_at   TEXT NOT NULL DEFAULT '',"
        "  last_used_at TEXT NOT NULL DEFAULT '',"
        "  revoked_at   TEXT"
        ")"
    )

    # ------------------------------------------------------------------
    # 4. pairing_codes
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS pairing_codes ("
        "  id                   TEXT PRIMARY KEY,"
        "  code_hash            TEXT NOT NULL DEFAULT '',"
        "  requested_scopes_json TEXT NOT NULL DEFAULT '[]',"
        "  expires_at           TEXT NOT NULL DEFAULT '',"
        "  used_at              TEXT,"
        "  attempts             INTEGER NOT NULL DEFAULT 0"
        ")"
    )

    # ------------------------------------------------------------------
    # 5. source_documents
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS source_documents ("
        "  id           TEXT PRIMARY KEY,"
        "  project_id   TEXT NOT NULL,"
        "  kind         TEXT NOT NULL DEFAULT '',"
        "  title        TEXT NOT NULL DEFAULT '',"
        "  external_ref TEXT,"
        "  created_at   TEXT NOT NULL DEFAULT '',"
        "  archived_at  TEXT,"
        "  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE RESTRICT"
        ")"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_project_external_ref "
        "ON source_documents(project_id, external_ref) "
        "WHERE external_ref IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # 6. source_versions
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS source_versions ("
        "  id                    TEXT PRIMARY KEY,"
        "  source_id             TEXT NOT NULL,"
        "  version_no            INTEGER NOT NULL,"
        "  content               TEXT NOT NULL DEFAULT '',"
        "  content_hash          TEXT NOT NULL DEFAULT '',"
        "  raw_content_hash      TEXT NOT NULL DEFAULT '',"
        "  external_revision_id  TEXT,"
        "  normalization_json    TEXT NOT NULL DEFAULT '{}',"
        "  char_count            INTEGER NOT NULL DEFAULT 0,"
        "  byte_count            INTEGER NOT NULL DEFAULT 0,"
        "  created_at            TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (source_id) REFERENCES source_documents(id) ON DELETE CASCADE"
        ")"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sv_source_version "
        "ON source_versions(source_id, version_no)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sv_source_hash "
        "ON source_versions(source_id, content_hash)"
    )
    # external_revision_id: NULL-able, only enforce uniqueness for non-NULL
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sv_source_ext_rev "
        "ON source_versions(source_id, external_revision_id) "
        "WHERE external_revision_id IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # 7. chapter_boundary_sets
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chapter_boundary_sets ("
        "  id                 TEXT PRIMARY KEY,"
        "  source_version_id  TEXT NOT NULL,"
        "  version_no         INTEGER NOT NULL DEFAULT 1,"
        "  detector_version   TEXT NOT NULL DEFAULT '',"
        "  status             TEXT NOT NULL DEFAULT 'pending',"
        "  created_at         TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (source_version_id) REFERENCES source_versions(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 8. chapter_boundaries
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chapter_boundaries ("
        "  set_id        TEXT NOT NULL,"
        "  ordinal       INTEGER NOT NULL,"
        "  title         TEXT NOT NULL DEFAULT '',"
        "  start_offset  INTEGER NOT NULL DEFAULT 0,"
        "  end_offset    INTEGER NOT NULL DEFAULT 0,"
        "  confidence    REAL NOT NULL DEFAULT 1.0,"
        "  detector      TEXT NOT NULL DEFAULT '',"
        "  PRIMARY KEY (set_id, ordinal),"
        "  FOREIGN KEY (set_id) REFERENCES chapter_boundary_sets(id) ON DELETE CASCADE,"
        "  CHECK(start_offset >= 0 AND end_offset >= start_offset)"
        ")"
    )

    # ------------------------------------------------------------------
    # 9. analysis_jobs
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_jobs ("
        "  id               TEXT PRIMARY KEY,"
        "  project_id       TEXT NOT NULL,"
        "  status           TEXT NOT NULL DEFAULT 'queued',"
        "  stage            TEXT NOT NULL DEFAULT '',"
        "  profile          TEXT NOT NULL DEFAULT '',"
        "  model_id         TEXT NOT NULL DEFAULT '',"
        "  prompt_version   TEXT NOT NULL DEFAULT '',"
        "  input_hash       TEXT NOT NULL DEFAULT '',"
        "  options_json     TEXT NOT NULL DEFAULT '{}',"
        "  external_ref     TEXT,"
        "  result_set_id    TEXT,"
        "  worker_id        TEXT NOT NULL DEFAULT '',"
        "  lease_expires_at TEXT NOT NULL DEFAULT '',"
        "  error_code       TEXT NOT NULL DEFAULT '',"
        "  error_message    TEXT NOT NULL DEFAULT '',"
        "  warnings_json    TEXT NOT NULL DEFAULT '[]',"
        "  total_chunks     INTEGER NOT NULL DEFAULT 0,"
        "  completed_chunks INTEGER NOT NULL DEFAULT 0,"
        "  created_at       TEXT NOT NULL DEFAULT '',"
        "  started_at       TEXT NOT NULL DEFAULT '',"
        "  finished_at      TEXT NOT NULL DEFAULT '',"
        "  updated_at       TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE RESTRICT,"
        f"  {_STATUS_CHECK}"
        ")"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_project_external_ref "
        "ON analysis_jobs(project_id, external_ref) "
        "WHERE external_ref IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # 10. analysis_job_sources
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_job_sources ("
        "  job_id             TEXT NOT NULL,"
        "  source_version_id  TEXT NOT NULL,"
        "  role               TEXT NOT NULL DEFAULT 'primary',"
        "  PRIMARY KEY (job_id, source_version_id),"
        "  FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE,"
        "  FOREIGN KEY (source_version_id) REFERENCES source_versions(id)"
        ")"
    )

    # ------------------------------------------------------------------
    # 11. analysis_job_chunks
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_job_chunks ("
        "  job_id        TEXT NOT NULL,"
        "  chunk_index   INTEGER NOT NULL,"
        "  status        TEXT NOT NULL DEFAULT 'queued',"
        "  attempts      INTEGER NOT NULL DEFAULT 0,"
        "  input_hash    TEXT NOT NULL DEFAULT '',"
        "  output_hash   TEXT NOT NULL DEFAULT '',"
        "  error_code    TEXT NOT NULL DEFAULT '',"
        "  error_message TEXT NOT NULL DEFAULT '',"
        "  started_at    TEXT NOT NULL DEFAULT '',"
        "  finished_at   TEXT NOT NULL DEFAULT '',"
        "  PRIMARY KEY (job_id, chunk_index),"
        "  FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 12. analysis_draft_entities
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_draft_entities ("
        "  job_id      TEXT NOT NULL,"
        "  entity_key  TEXT NOT NULL,"
        "  payload_json TEXT NOT NULL DEFAULT '{}',"
        "  PRIMARY KEY (job_id, entity_key),"
        "  FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 13. analysis_draft_relationships
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_draft_relationships ("
        "  job_id          TEXT NOT NULL,"
        "  relationship_key TEXT NOT NULL,"
        "  payload_json    TEXT NOT NULL DEFAULT '{}',"
        "  PRIMARY KEY (job_id, relationship_key),"
        "  FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 14. result_sets
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS result_sets ("
        "  id              TEXT PRIMARY KEY,"
        "  project_id      TEXT NOT NULL,"
        "  job_id          TEXT,"
        "  version_no      INTEGER NOT NULL DEFAULT 1,"
        "  origin          TEXT NOT NULL DEFAULT '',"
        "  input_hash      TEXT NOT NULL DEFAULT '',"
        "  profile         TEXT NOT NULL DEFAULT '',"
        "  model_id        TEXT,"
        "  prompt_version  TEXT NOT NULL DEFAULT '',"
        "  coverage_json   TEXT NOT NULL DEFAULT '{}',"
        "  warnings_json   TEXT NOT NULL DEFAULT '[]',"
        "  created_at      TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE RESTRICT,"
        "  FOREIGN KEY (job_id) REFERENCES analysis_jobs(id)"
        ")"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_rs_project_version "
        "ON result_sets(project_id, version_no)"
    )
    # job_id uniqueness: NULL values are allowed to repeat (legacy snapshots)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_rs_job "
        "ON result_sets(job_id) WHERE job_id IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # 15. result_entities
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS result_entities ("
        "  result_set_id   TEXT NOT NULL,"
        "  entity_key      TEXT NOT NULL,"
        "  name            TEXT NOT NULL DEFAULT '',"
        "  type            TEXT NOT NULL DEFAULT '',"
        "  sect            TEXT NOT NULL DEFAULT '',"
        "  first_chapter   TEXT NOT NULL DEFAULT '',"
        "  confidence      REAL NOT NULL DEFAULT 1.0,"
        "  evidence_level  TEXT NOT NULL DEFAULT '',"
        "  PRIMARY KEY (result_set_id, entity_key),"
        "  FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 16. result_relationships
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS result_relationships ("
        "  result_set_id      TEXT NOT NULL,"
        "  relationship_key   TEXT NOT NULL,"
        "  source_key         TEXT NOT NULL DEFAULT '',"
        "  target_key         TEXT NOT NULL DEFAULT '',"
        "  raw_label          TEXT NOT NULL DEFAULT '',"
        "  normalized_type    TEXT NOT NULL DEFAULT '',"
        "  direction          TEXT NOT NULL DEFAULT 'undirected',"
        "  confidence         REAL NOT NULL DEFAULT 1.0,"
        "  evidence_level     TEXT NOT NULL DEFAULT '',"
        "  PRIMARY KEY (result_set_id, relationship_key),"
        "  FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE"
        ")"
    )

    # ------------------------------------------------------------------
    # 17. evidence_spans  (must come before relationship_occurrences FK)
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS evidence_spans ("
        "  id                 TEXT PRIMARY KEY,"
        "  result_set_id      TEXT NOT NULL,"
        "  source_version_id  TEXT NOT NULL,"
        "  subject_type       TEXT NOT NULL DEFAULT '',"
        "  subject_key        TEXT NOT NULL DEFAULT '',"
        "  chapter            TEXT NOT NULL DEFAULT '',"
        "  start_offset       INTEGER NOT NULL DEFAULT 0,"
        "  end_offset         INTEGER NOT NULL DEFAULT 0,"
        "  quote_hash         TEXT NOT NULL DEFAULT '',"
        "  granularity        TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE,"
        "  FOREIGN KEY (source_version_id) REFERENCES source_versions(id),"
        "  CHECK(start_offset >= 0 AND end_offset >= start_offset)"
        ")"
    )

    # ------------------------------------------------------------------
    # 18. relationship_occurrences
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS relationship_occurrences ("
        "  result_set_id      TEXT NOT NULL,"
        "  relationship_key   TEXT NOT NULL,"
        "  ordinal            INTEGER NOT NULL,"
        "  chapter            TEXT NOT NULL DEFAULT '',"
        "  stage              TEXT NOT NULL DEFAULT '',"
        "  evidence_id        TEXT,"
        "  PRIMARY KEY (result_set_id, relationship_key, ordinal),"
        "  FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE,"
        "  FOREIGN KEY (evidence_id) REFERENCES evidence_spans(id)"
        ")"
    )

    # ------------------------------------------------------------------
    # 19. entity_alias_rules
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entity_alias_rules ("
        "  id              TEXT PRIMARY KEY,"
        "  project_id      TEXT NOT NULL,"
        "  alias_label     TEXT NOT NULL DEFAULT '',"
        "  canonical_label TEXT NOT NULL DEFAULT '',"
        "  source          TEXT NOT NULL DEFAULT '',"
        "  created_at      TEXT NOT NULL DEFAULT '',"
        "  archived_at     TEXT,"
        "  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE"
        ")"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_active_alias_rule "
        "ON entity_alias_rules(project_id, alias_label) "
        "WHERE archived_at IS NULL"
    )

    # ------------------------------------------------------------------
    # 20. project_result_heads
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS project_result_heads ("
        "  project_id    TEXT PRIMARY KEY,"
        "  result_set_id TEXT NOT NULL,"
        "  updated_at    TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,"
        "  FOREIGN KEY (result_set_id) REFERENCES result_sets(id)"
        ")"
    )

    # ------------------------------------------------------------------
    # 21. idempotency_records
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS idempotency_records ("
        "  client_id       TEXT NOT NULL,"
        "  route           TEXT NOT NULL DEFAULT '',"
        "  idempotency_key TEXT NOT NULL DEFAULT '',"
        "  request_hash    TEXT NOT NULL DEFAULT '',"
        "  status_code     INTEGER NOT NULL DEFAULT 0,"
        "  response_json   TEXT NOT NULL DEFAULT '{}',"
        "  resource_id     TEXT NOT NULL DEFAULT '',"
        "  expires_at      TEXT NOT NULL DEFAULT '',"
        "  PRIMARY KEY (client_id, route, idempotency_key)"
        ")"
    )

    # ------------------------------------------------------------------
    # 22. event_log
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS event_log ("
        "  cursor        INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  project_id    TEXT NOT NULL DEFAULT '',"
        "  event_type    TEXT NOT NULL DEFAULT '',"
        "  resource_type TEXT NOT NULL DEFAULT '',"
        "  resource_id   TEXT NOT NULL DEFAULT '',"
        "  payload_json  TEXT NOT NULL DEFAULT '{}',"
        "  occurred_at   TEXT NOT NULL DEFAULT ''"
        ")"
    )

    # ------------------------------------------------------------------
    # 23. audit_log
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audit_log ("
        "  id            TEXT PRIMARY KEY,"
        "  request_id    TEXT NOT NULL DEFAULT '',"
        "  client_id     TEXT NOT NULL DEFAULT '',"
        "  action        TEXT NOT NULL DEFAULT '',"
        "  resource_type TEXT NOT NULL DEFAULT '',"
        "  resource_id   TEXT NOT NULL DEFAULT '',"
        "  outcome       TEXT NOT NULL DEFAULT '',"
        "  occurred_at   TEXT NOT NULL DEFAULT ''"
        ")"
    )

    # ------------------------------------------------------------------
    # 24. upload_sessions
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS upload_sessions ("
        "  id             TEXT PRIMARY KEY,"
        "  client_id      TEXT NOT NULL,"
        "  project_id     TEXT,"
        "  expected_bytes INTEGER NOT NULL DEFAULT 0,"
        "  received_bytes INTEGER NOT NULL DEFAULT 0,"
        "  expected_hash  TEXT NOT NULL DEFAULT '',"
        "  temp_name      TEXT NOT NULL DEFAULT '',"
        "  status         TEXT NOT NULL DEFAULT 'pending',"
        "  expires_at     TEXT NOT NULL DEFAULT '',"
        "  created_at     TEXT NOT NULL DEFAULT '',"
        "  updated_at     TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (client_id) REFERENCES api_clients(id),"
        "  FOREIGN KEY (project_id) REFERENCES projects(id)"
        ")"
    )

    # ------------------------------------------------------------------
    # 25. operation_jobs
    # ------------------------------------------------------------------
    conn.execute(
        "CREATE TABLE IF NOT EXISTS operation_jobs ("
        "  id               TEXT PRIMARY KEY,"
        "  project_id       TEXT,"
        "  kind             TEXT NOT NULL DEFAULT '',"
        "  status           TEXT NOT NULL DEFAULT 'queued',"
        "  options_json     TEXT NOT NULL DEFAULT '{}',"
        "  progress_json    TEXT NOT NULL DEFAULT '{}',"
        "  artifact_name    TEXT NOT NULL DEFAULT '',"
        "  worker_id        TEXT NOT NULL DEFAULT '',"
        "  lease_expires_at TEXT NOT NULL DEFAULT '',"
        "  error_code       TEXT NOT NULL DEFAULT '',"
        "  error_message    TEXT NOT NULL DEFAULT '',"
        "  created_at       TEXT NOT NULL DEFAULT '',"
        "  started_at       TEXT NOT NULL DEFAULT '',"
        "  finished_at      TEXT NOT NULL DEFAULT '',"
        "  updated_at       TEXT NOT NULL DEFAULT '',"
        "  FOREIGN KEY (project_id) REFERENCES projects(id),"
        f"  {_STATUS_CHECK}"
        ")"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _add_column_if_missing(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    col_type: str,
) -> None:
    """ALTER TABLE ADD COLUMN, silently ignoring 'duplicate column' errors."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
    except sqlite3.OperationalError as e:
        if "duplicate column" in str(e).lower():
            return
        raise
