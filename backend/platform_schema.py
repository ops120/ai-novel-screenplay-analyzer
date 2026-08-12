"""Platform schema DDL — creates all v1 tables needed by Tasks 9-10.

Called from init_db() or standalone migration. Tables that already exist are
silently skipped (CREATE TABLE IF NOT EXISTS).
"""

import sqlite3


def init_platform_schema(conn: sqlite3.Connection):
    """Create all platform tables. Idempotent."""

    conn.execute('''CREATE TABLE IF NOT EXISTS source_documents (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'manuscript',
        title TEXT NOT NULL DEFAULT '',
        external_ref TEXT,
        created_at TEXT NOT NULL DEFAULT '',
        archived_at TEXT,
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    )''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_project_external_ref
        ON source_documents(project_id, external_ref)
        WHERE external_ref IS NOT NULL''')

    conn.execute('''CREATE TABLE IF NOT EXISTS source_versions (
        id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        version_no INTEGER NOT NULL,
        content TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        raw_content_hash TEXT NOT NULL DEFAULT '',
        external_revision_id TEXT,
        normalization_json TEXT NOT NULL DEFAULT '{}',
        char_count INTEGER NOT NULL DEFAULT 0,
        byte_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (source_id) REFERENCES source_documents(id) ON DELETE CASCADE
    )''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_sv_source_version
        ON source_versions(source_id, version_no)''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_sv_source_hash
        ON source_versions(source_id, content_hash)''')

    conn.execute('''CREATE TABLE IF NOT EXISTS analysis_jobs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        stage TEXT NOT NULL DEFAULT 'analyzing',
        profile TEXT NOT NULL DEFAULT 'default',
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
    )''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_project_external_ref
        ON analysis_jobs(project_id, external_ref)
        WHERE external_ref IS NOT NULL''')

    conn.execute('''CREATE TABLE IF NOT EXISTS analysis_job_sources (
        job_id TEXT NOT NULL,
        source_version_id TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'primary',
        PRIMARY KEY (job_id, source_version_id),
        FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE,
        FOREIGN KEY (source_version_id) REFERENCES source_versions(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS analysis_job_chunks (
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
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS analysis_draft_entities (
        job_id TEXT NOT NULL,
        entity_key TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (job_id, entity_key),
        FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS analysis_draft_relationships (
        job_id TEXT NOT NULL,
        relationship_key TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (job_id, relationship_key),
        FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS result_sets (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        job_id TEXT,
        version_no INTEGER NOT NULL,
        origin TEXT NOT NULL DEFAULT 'analysis',
        input_hash TEXT NOT NULL DEFAULT '',
        profile TEXT NOT NULL DEFAULT 'default',
        model_id TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL DEFAULT '',
        coverage_json TEXT NOT NULL DEFAULT '{}',
        warnings_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
        FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE SET NULL
    )''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_rs_project_version
        ON result_sets(project_id, version_no)''')

    conn.execute('''CREATE TABLE IF NOT EXISTS result_entities (
        result_set_id TEXT NOT NULL,
        entity_key TEXT NOT NULL,
        name TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT '',
        sect TEXT NOT NULL DEFAULT '',
        first_chapter TEXT NOT NULL DEFAULT '',
        confidence REAL NOT NULL DEFAULT 0.0,
        evidence_level TEXT NOT NULL DEFAULT 'chapter_only',
        PRIMARY KEY (result_set_id, entity_key),
        FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS result_relationships (
        result_set_id TEXT NOT NULL,
        relationship_key TEXT NOT NULL,
        source_key TEXT NOT NULL,
        target_key TEXT NOT NULL,
        raw_label TEXT NOT NULL,
        normalized_type TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL DEFAULT 'directed',
        confidence REAL NOT NULL DEFAULT 0.0,
        evidence_level TEXT NOT NULL DEFAULT 'chapter_only',
        PRIMARY KEY (result_set_id, relationship_key),
        FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS relationship_occurrences (
        result_set_id TEXT NOT NULL,
        relationship_key TEXT NOT NULL,
        ordinal INTEGER NOT NULL,
        chapter TEXT NOT NULL DEFAULT '',
        stage TEXT NOT NULL DEFAULT '',
        evidence_id TEXT,
        PRIMARY KEY (result_set_id, relationship_key, ordinal),
        FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE,
        FOREIGN KEY (evidence_id) REFERENCES evidence_spans(id) ON DELETE SET NULL
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS evidence_spans (
        id TEXT PRIMARY KEY,
        result_set_id TEXT NOT NULL,
        source_version_id TEXT NOT NULL DEFAULT '',
        subject_type TEXT NOT NULL DEFAULT '',
        subject_key TEXT NOT NULL DEFAULT '',
        chapter TEXT NOT NULL DEFAULT '',
        start_offset INTEGER NOT NULL DEFAULT 0,
        end_offset INTEGER NOT NULL DEFAULT 0,
        quote_hash TEXT NOT NULL DEFAULT '',
        granularity TEXT NOT NULL DEFAULT 'chunk',
        FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS project_result_heads (
        project_id TEXT PRIMARY KEY,
        result_set_id TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
        FOREIGN KEY (result_set_id) REFERENCES result_sets(id) ON DELETE CASCADE
    )''')

    conn.execute('''CREATE TABLE IF NOT EXISTS event_log (
        cursor INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT,
        event_type TEXT NOT NULL,
        resource_type TEXT NOT NULL DEFAULT '',
        resource_id TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT '{}',
        occurred_at TEXT NOT NULL DEFAULT ''
    )''')
