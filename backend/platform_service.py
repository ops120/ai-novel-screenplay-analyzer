"""Platform service layer: bridges old /api/* routes to platform state.

Provides helper functions that old routes delegate to, maintaining backward-
compatible response shapes while writing/reading from platform tables
(analysis_jobs, source_versions, result_sets, project_result_heads).

When platform tables don't exist yet (pre-migration), functions gracefully
fall back to legacy tables.
"""

import json
import secrets
import time
import hashlib


# -------- Schema --------

def init_platform_schema(conn):
    """Create platform tables needed by Task 12. Called from init_db()."""
    # Add platform columns to existing projects table if missing
    for col, col_type in [
        ("external_ref", "TEXT"),
        ("archived_at", "TEXT"),
        ("revision", "INTEGER NOT NULL DEFAULT 0"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
    ]:
        try:
            conn.execute(f"ALTER TABLE projects ADD COLUMN {col} {col_type}")
        except Exception:
            pass
    # v003: add secret-encryption columns to llm_models if missing
    _existing_model_cols = {c[1] for c in conn.execute("PRAGMA table_info(llm_models)").fetchall()}
    for _col, _ct in [
        ("api_key_ciphertext", "TEXT"),
        ("key_version", "INTEGER NOT NULL DEFAULT 0"),
        ("secret_migrated_at", "TEXT"),
        ("archived_at", "TEXT"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
    ]:
        if _col not in _existing_model_cols:
            try:
                conn.execute(f"ALTER TABLE llm_models ADD COLUMN {_col} {_ct}")
            except Exception:
                pass
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_external_ref "
            "ON projects(external_ref) WHERE external_ref IS NOT NULL"
        )
    except Exception:
        pass
    print("✅ Task 12: added projects.archived_at", flush=True)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sources (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0,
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
            char_count INTEGER NOT NULL DEFAULT 0,
            external_revision_id TEXT,
            created_at INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE,
            UNIQUE(source_id, version_number),
            UNIQUE(source_id, external_revision_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            stage TEXT NOT NULL DEFAULT '',
            profile TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL DEFAULT '',
            prompt_version TEXT NOT NULL DEFAULT '',
            input_hash TEXT NOT NULL DEFAULT '',
            options_json TEXT NOT NULL DEFAULT '{}',
            external_ref TEXT,
            result_set_id TEXT,
            worker_id TEXT,
            lease_expires_at TEXT,
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            warnings_json TEXT NOT NULL DEFAULT '[]',
            total_chunks INTEGER NOT NULL DEFAULT 0,
            completed_chunks INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_analysis_jobs_project
        ON analysis_jobs(project_id, status)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_job_chunks (
            job_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            input_hash TEXT NOT NULL DEFAULT '',
            output_hash TEXT NOT NULL DEFAULT '',
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            finished_at TEXT,
            PRIMARY KEY (job_id, chunk_index),
            FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS result_sets (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            job_id TEXT,
            version_number INTEGER NOT NULL,
            origin TEXT NOT NULL DEFAULT 'analysis',
            input_hash TEXT NOT NULL DEFAULT '',
            profile TEXT NOT NULL DEFAULT '',
            model_id TEXT,
            prompt_version TEXT NOT NULL DEFAULT '',
            coverage_json TEXT NOT NULL DEFAULT '{}',
            warnings_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
            UNIQUE(project_id, version_number)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS result_entities (
            result_set_id TEXT NOT NULL,
            entity_key TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            type TEXT NOT NULL DEFAULT '',
            sect TEXT NOT NULL DEFAULT '',
            first_chapter TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0.0,
            evidence_level TEXT NOT NULL DEFAULT 'chapter_only',
            PRIMARY KEY (result_set_id, entity_key),
            FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS result_relationships (
            result_set_id TEXT NOT NULL,
            relationship_key TEXT NOT NULL,
            source_key TEXT NOT NULL,
            target_key TEXT NOT NULL,
            raw_label TEXT NOT NULL DEFAULT '',
            normalized_type TEXT NOT NULL DEFAULT '',
            direction TEXT NOT NULL DEFAULT 'source_to_target',
            confidence REAL NOT NULL DEFAULT 0.0,
            evidence_level TEXT NOT NULL DEFAULT 'chapter_only',
            PRIMARY KEY (result_set_id, relationship_key),
            FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS project_result_heads (
            project_id TEXT PRIMARY KEY,
            result_set_id TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
            FOREIGN KEY (result_set_id) REFERENCES result_sets(id)
        )
    """)
    # Platform tables needed by v1 API (Tasks 5, 13, 14, 15)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS api_clients (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            token_hash TEXT NOT NULL UNIQUE,
            scopes TEXT NOT NULL DEFAULT '[]',
            mode TEXT NOT NULL DEFAULT 'external',
            revoked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '',
            last_used_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pairing_codes (
            code_hash TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            scopes TEXT NOT NULL DEFAULT '[]',
            mode TEXT NOT NULL DEFAULT 'external',
            used INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS idempotency_records (
            client_id TEXT NOT NULL,
            route TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL DEFAULT '',
            status_code INTEGER NOT NULL DEFAULT 200,
            response_json TEXT NOT NULL DEFAULT '{}',
            resource_id TEXT,
            expires_at TEXT,
            PRIMARY KEY (client_id, route, idempotency_key)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS event_log (
            cursor INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT,
            event_type TEXT NOT NULL DEFAULT '',
            resource_type TEXT NOT NULL DEFAULT '',
            resource_id TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            occurred_at TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL DEFAULT '',
            client_id TEXT,
            action TEXT NOT NULL DEFAULT '',
            resource_type TEXT NOT NULL DEFAULT '',
            resource_id TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_alias_rules (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            alias_label TEXT NOT NULL,
            canonical_label TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL DEFAULT '',
            archived_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_active_alias_rule
        ON entity_alias_rules(project_id, alias_label)
        WHERE archived_at IS NULL
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS relationship_occurrences (
            result_set_id TEXT NOT NULL,
            relationship_key TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            chapter TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            evidence_id TEXT,
            PRIMARY KEY (result_set_id, relationship_key, ordinal),
            FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS evidence_spans (
            id TEXT PRIMARY KEY,
            result_set_id TEXT NOT NULL,
            source_version_id TEXT,
            subject_type TEXT NOT NULL DEFAULT '',
            subject_key TEXT NOT NULL DEFAULT '',
            chapter TEXT NOT NULL DEFAULT '',
            start_offset INTEGER NOT NULL DEFAULT 0,
            end_offset INTEGER NOT NULL DEFAULT 0,
            quote_hash TEXT NOT NULL DEFAULT '',
            granularity TEXT NOT NULL DEFAULT 'chapter_only',
            FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS upload_sessions (
            id TEXT PRIMARY KEY,
            client_id TEXT,
            project_id TEXT,
            expected_bytes INTEGER NOT NULL DEFAULT 0,
            received_bytes INTEGER NOT NULL DEFAULT 0,
            expected_hash TEXT NOT NULL DEFAULT '',
            temp_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            expires_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS operation_jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            kind TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            options_json TEXT NOT NULL DEFAULT '{}',
            progress_json TEXT NOT NULL DEFAULT '{}',
            artifact_name TEXT NOT NULL DEFAULT '',
            worker_id TEXT,
            lease_expires_at TEXT,
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            checksum TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_draft_entities (
            job_id TEXT NOT NULL,
            entity_key TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (job_id, entity_key),
            FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_draft_relationships (
            job_id TEXT NOT NULL,
            relationship_key TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (job_id, relationship_key),
            FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_job_sources (
            job_id TEXT NOT NULL,
            source_version_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'primary',
            PRIMARY KEY (job_id, source_version_id),
            FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chapter_boundary_sets (
            id TEXT PRIMARY KEY,
            source_version_id TEXT NOT NULL,
            detector_version TEXT NOT NULL DEFAULT 'v1',
            manual INTEGER NOT NULL DEFAULT 0,
            boundaries_json TEXT NOT NULL DEFAULT '[]',
            created_at INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (source_version_id) REFERENCES source_versions(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chapter_boundaries (
            set_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            start_offset INTEGER NOT NULL DEFAULT 0,
            end_offset INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            detector TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (set_id, ordinal),
            FOREIGN KEY (set_id) REFERENCES chapter_boundary_sets(id) ON DELETE CASCADE
        )
    """)


# -------- Source version helpers --------

def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _new_id(prefix=""):
    return f"{prefix}{secrets.token_urlsafe(12)}"


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def get_or_create_source(conn, project_id: str) -> str:
    """Get or create a manuscript source for the project.
    Returns source id."""
    row = conn.execute(
        "SELECT id FROM sources WHERE project_id=? LIMIT 1",
        (project_id,),
    ).fetchone()
    if row:
        return row["id"]
    sid = _new_id("src_")
    now_ts = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO sources (id, project_id, name, created_at) VALUES (?,?,?,?)",
        (sid, project_id, "Imported Text", now_ts),
    )
    return sid


def append_source_version(conn, project_id: str, text: str, encoding: str = "utf-8") -> dict:
    """Append an immutable source_version for the given text.
    If the same content hash exists, returns the existing version (dedup).
    Returns dict with version info."""
    source_id = get_or_create_source(conn, project_id)
    ch = _content_hash(text)

    # Check for dedup
    existing = conn.execute(
        "SELECT id, version_number FROM source_versions WHERE source_id=? AND content_hash=?",
        (source_id, ch),
    ).fetchone()
    if existing:
        return {"id": existing["id"], "version_number": existing["version_number"], "deduplicated": True}

    # Get next version_number
    row = conn.execute(
        "SELECT COALESCE(MAX(version_number), 0) AS max_v FROM source_versions WHERE source_id=?",
        (source_id,),
    ).fetchone()
    next_v = (row["max_v"] if row else 0) + 1

    vid = _new_id("sv_")
    now_ts = int(time.time() * 1000)
    char_count = len(text)
    conn.execute(
        """INSERT INTO source_versions
           (id, source_id, version_number, text, content_hash, char_count, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (vid, source_id, next_v, text, ch, char_count, now_ts),
    )
    return {"id": vid, "version_number": next_v, "deduplicated": False}


# -------- AnalysisJob helpers --------

def create_analysis_job(conn, project_id: str, total_chunks: int,
                        model_id: str = "", options: dict = None) -> str:
    """Create an analysis_jobs record. Returns job id.
    Also creates chunk records for tracking."""
    job_id = _new_id("job_")
    now = _now_iso()
    options_json = json.dumps(options or {}, ensure_ascii=False)
    conn.execute(
        """INSERT INTO analysis_jobs
           (id, project_id, status, model_id, options_json,
            total_chunks, completed_chunks, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (job_id, project_id, "queued", model_id, options_json,
         total_chunks, 0, now, now),
    )
    # Create chunk records
    for i in range(total_chunks):
        conn.execute(
            "INSERT INTO analysis_job_chunks (job_id, chunk_index, status) VALUES (?,?,?)",
            (job_id, i, "pending"),
        )
    return job_id


def get_analysis_job(conn, job_id: str) -> dict:
    """Get analysis_job as dict, or None."""
    row = conn.execute("SELECT * FROM analysis_jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def get_active_job_for_project(conn, project_id: str) -> dict:
    """Get the active (queued/running/pausing/paused) job for a project, or None."""
    row = conn.execute(
        "SELECT * FROM analysis_jobs WHERE project_id=? AND status IN ('queued','running','pausing','paused') LIMIT 1",
        (project_id,),
    ).fetchone()
    return dict(row) if row else None


def update_job_status(conn, job_id: str, status: str, **kwargs):
    """Update analysis_jobs status and optional fields."""
    sets = ["status=?", "updated_at=?"]
    params = [status, _now_iso()]
    for key in ("error_code", "error_message", "worker_id", "lease_expires_at",
                "result_set_id", "completed_chunks", "started_at", "finished_at"):
        if key in kwargs:
            sets.append(f"{key}=?")
            params.append(kwargs[key])
    params.append(job_id)
    conn.execute(f"UPDATE analysis_jobs SET {', '.join(sets)} WHERE id=?", params)


def update_job_chunk(conn, job_id: str, chunk_index: int, status: str,
                     error_message: str = "", output_hash: str = ""):
    """Update a chunk's status in analysis_job_chunks."""
    now = _now_iso()
    finished_at = now if status in ("succeeded", "failed") else None
    conn.execute(
        """UPDATE analysis_job_chunks
           SET status=?, attempts=attempts+1, error_message=?,
               output_hash=?, finished_at=?
           WHERE job_id=? AND chunk_index=?""",
        (status, error_message, output_hash, finished_at, job_id, chunk_index),
    )
    # Update completed_chunks on the job
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM analysis_job_chunks WHERE job_id=? AND status IN ('succeeded','failed')",
        (job_id,),
    ).fetchone()
    completed = row["cnt"] if row else 0
    conn.execute(
        "UPDATE analysis_jobs SET completed_chunks=?, updated_at=? WHERE id=?",
        (completed, now, job_id),
    )


def get_job_chunks(conn, job_id: str) -> list:
    """Get all chunks for a job."""
    rows = conn.execute(
        "SELECT * FROM analysis_job_chunks WHERE job_id=? ORDER BY chunk_index",
        (job_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_job_progress(conn, project_id: str) -> dict:
    """Get the latest job's progress for a project (for progress_repository adapter).
    Returns None if no job exists."""
    row = conn.execute(
        """SELECT * FROM analysis_jobs
           WHERE project_id=?
           ORDER BY created_at DESC LIMIT 1""",
        (project_id,),
    ).fetchone()
    if not row:
        return None
    row = dict(row)
    # Get chunks info
    chunks = get_job_chunks(conn, row["id"])
    failed_chunks = [c for c in chunks if c["status"] == "failed"]
    return {
        "projectId": project_id,
        "jobId": row["id"],
        "status": row["status"],
        "totalChunks": row["total_chunks"],
        "completedChunks": row["completed_chunks"],
        "failedCount": len(failed_chunks),
        "modelId": row["model_id"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "errorMessage": row["error_message"],
    }


# -------- ResultSet helpers --------

def publish_result_set(conn, project_id: str, job_id: str,
                       entities: list, relationships: list) -> str:
    """Publish a result set from completed job results. Returns result_set_id.
    entities: list of dicts with {entity_key, name, type, sect, first_chapter}
    relationships: list of dicts with {relationship_key, source_key, target_key, raw_label}
    """
    # Get next version_number
    row = conn.execute(
        "SELECT COALESCE(MAX(version_number), 0) AS max_v FROM result_sets WHERE project_id=?",
        (project_id,),
    ).fetchone()
    next_v = (row["max_v"] if row else 0) + 1

    rs_id = _new_id("rs_")
    now = _now_iso()
    conn.execute(
        """INSERT INTO result_sets
           (id, project_id, job_id, version_number, origin, created_at)
           VALUES (?,?,?,?,?,?)""",
        (rs_id, project_id, job_id, next_v, "analysis", now),
    )

    # Write entities
    for e in entities:
        conn.execute(
            """INSERT OR REPLACE INTO result_entities
               (result_set_id, entity_key, name, type, sect, first_chapter)
               VALUES (?,?,?,?,?,?)""",
            (rs_id, e.get("entity_key", ""), e.get("name", ""),
             e.get("type", ""), e.get("sect", ""), e.get("first_chapter", "")),
        )

    # Write relationships
    for r in relationships:
        conn.execute(
            """INSERT OR REPLACE INTO result_relationships
               (result_set_id, relationship_key, source_key, target_key, raw_label)
               VALUES (?,?,?,?,?)""",
            (rs_id, r.get("relationship_key", ""), r.get("source_key", ""),
             r.get("target_key", ""), r.get("raw_label", "")),
        )

    # Update project_result_heads
    conn.execute(
        """INSERT INTO project_result_heads (project_id, result_set_id, updated_at)
           VALUES (?,?,?)
           ON CONFLICT(project_id) DO UPDATE SET
               result_set_id=excluded.result_set_id,
               updated_at=excluded.updated_at""",
        (project_id, rs_id, now),
    )

    # Update the job with result_set_id
    conn.execute(
        "UPDATE analysis_jobs SET result_set_id=?, updated_at=? WHERE id=?",
        (rs_id, now, job_id),
    )

    return rs_id


def get_current_result_set_id(conn, project_id: str) -> str:
    """Get the current result_set_id for a project, or None."""
    row = conn.execute(
        "SELECT result_set_id FROM project_result_heads WHERE project_id=?",
        (project_id,),
    ).fetchone()
    return row["result_set_id"] if row else None


def result_set_to_nodes_edges(conn, result_set_id: str) -> dict:
    """Convert a ResultSet to old nodes/edges shape.
    Returns {"nodes": [...], "edges": [...]}"""
    entities = conn.execute(
        "SELECT * FROM result_entities WHERE result_set_id=?",
        (result_set_id,),
    ).fetchall()
    relationships = conn.execute(
        "SELECT * FROM result_relationships WHERE result_set_id=?",
        (result_set_id,),
    ).fetchall()

    nodes = []
    for e in entities:
        nodes.append({
            "id": e["entity_key"],
            "label": e["name"],
            "sect": e["sect"],
            "chapter": e["first_chapter"],
        })

    edges = []
    for r in relationships:
        edges.append({
            "id": r["relationship_key"],
            "source": r["source_key"],
            "target": r["target_key"],
            "label": r["raw_label"],
            "chapter": "",
            "occurrence": 1,
        })

    return {"nodes": nodes, "edges": edges}


# -------- Cross-execution guard --------

def check_no_conflicting_execution(conn, project_id: str, source: str = "legacy"):
    """Ensure no conflicting execution exists between old runner and v1 runner.

    Args:
        source: 'legacy' means old /api route is trying to run;
                'v1' means v1 API is trying to submit a job.

    Raises ValueError with a descriptive message if conflict exists.
    """
    if source == "legacy":
        # Old route: check for active v1 job
        job = get_active_job_for_project(conn, project_id)
        if job:
            raise ValueError(
                f"project {project_id!r} has an active v1 analysis job ({job['id']}, "
                f"status={job['status']}); cannot run legacy task simultaneously"
            )
        # Also check tasks table for active legacy task
        row = conn.execute(
            "SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running','paused') LIMIT 1",
            (project_id,),
        ).fetchone()
        if row:
            raise ValueError(
                f"project {project_id!r} already has an active legacy task ({row['id']})"
            )
    else:  # v1
        # v1 route: check for active legacy task
        row = conn.execute(
            "SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running','paused') LIMIT 1",
            (project_id,),
        ).fetchone()
        if row:
            raise ValueError(
                f"project {project_id!r} has an active legacy task ({row['id']}); "
                f"cannot submit v1 job simultaneously"
            )
