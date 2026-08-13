"""Job repository — unified API for analysis_jobs and analysis_job_chunks.

Provides:
  - init_jobs_schema() — delegates to platform_schema
  - Class-based JobRepository (used by result_service.py, job_runner.py)
  - Function-based API (used by services/job_service.py, test_v1_jobs.py)

All APIs work with the platform_schema table definitions:
  - analysis_jobs: id, project_id, status, stage, profile, model_id, ...
  - analysis_job_chunks: (job_id, chunk_index), status, attempts, ...
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, Dict, List, Optional


# --------------- Schema ---------------

def init_jobs_schema(conn) -> None:
    """Create analysis_jobs and analysis_job_chunks tables (idempotent).

    Delegates to platform_schema if available, otherwise creates minimal tables.
    """
    from platform_schema import init_platform_schema
    init_platform_schema(conn)


# --------------- Helpers ---------------

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _new_id() -> str:
    return "job_" + secrets.token_urlsafe(12)


def _parse_json(raw: Optional[str], default=None):
    if not raw:
        return default if default is not None else {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default if default is not None else {}


def _job_row_to_dict(row) -> Dict[str, Any]:
    """Convert a sqlite3.Row to an API-friendly dict."""
    if row is None:
        return {}
    d = dict(row)
    d["options"] = _parse_json(d.get("options_json"), {})
    d["warnings"] = _parse_json(d.get("warnings_json"), [])
    # Extract source_version_ids from options_json if stored there
    opts = d["options"]
    d["source_version_ids"] = opts.get("source_version_ids", [])
    return d


def _chunk_row_to_dict(row) -> Dict[str, Any]:
    if row is None:
        return {}
    d = dict(row)
    # Provide a synthetic id for backward compatibility
    d["id"] = f"{d['job_id']}:c{d['chunk_index']}"
    return d


# --------------- Job CRUD (function-based) ---------------

def create_job(
    conn,
    *,
    job_id: str = None,
    project_id: str = "",
    source_version_ids: List[str] = None,
    profile: str = "default",
    model_id: str = "",
    input_hash: str = "",
    options: Dict[str, Any] = None,
    external_ref: str = "",
    prompt_version: str = "v1",
    total_chunks: int = 0,
) -> Dict[str, Any]:
    now = _now_iso()
    if job_id is None:
        job_id = _new_id()
    if source_version_ids is None:
        source_version_ids = []
    if options is None:
        options = {}

    # Store source_version_ids inside options_json
    merged_options = dict(options)
    merged_options["source_version_ids"] = source_version_ids
    options_json = json.dumps(merged_options, ensure_ascii=False)

    conn.execute(
        """INSERT INTO analysis_jobs
               (id, project_id, status, profile, model_id, prompt_version,
                input_hash, options_json, external_ref,
                total_chunks, created_at, updated_at)
           VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            job_id,
            project_id,
            profile,
            model_id,
            prompt_version,
            input_hash,
            options_json,
            external_ref or None,
            total_chunks,
            now,
            now,
        ),
    )
    return get_job(conn, job_id)


def create_chunks(conn, job_id: str, chunk_count: int) -> None:
    """Bulk-insert chunk rows for a new job."""
    now = _now_iso()
    for i in range(chunk_count):
        conn.execute(
            "INSERT OR IGNORE INTO analysis_job_chunks "
            "(job_id, chunk_index, status) VALUES (?, ?, 'pending')",
            (job_id, i),
        )


def get_job(conn, job_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM analysis_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    return _job_row_to_dict(row) if row else None


def list_jobs(
    conn, *, profile: Optional[str] = None, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM analysis_jobs WHERE 1=1"
    params: list = []
    if profile:
        sql += " AND profile = ?"
        params.append(profile)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC"
    return [_job_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]


def update_job_status(conn, job_id: str, status: str, **extra) -> None:
    """Set status + any extra column; always bump updated_at."""
    sets = ["status = ?", "updated_at = ?"]
    params: list = [status, _now_iso()]
    for col, val in extra.items():
        sets.append(f"{col} = ?")
        params.append(val)
    params.append(job_id)
    conn.execute(
        f"UPDATE analysis_jobs SET {', '.join(sets)} WHERE id = ?", params
    )


def set_checkpoint(conn, job_id: str, checkpoint: Dict[str, Any]) -> None:
    """Store checkpoint in options_json."""
    row = conn.execute(
        "SELECT options_json FROM analysis_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    opts = _parse_json(row["options_json"] if row else None, {})
    opts["checkpoint"] = checkpoint
    conn.execute(
        "UPDATE analysis_jobs SET options_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(opts, ensure_ascii=False), _now_iso(), job_id),
    )


def set_error_summary(conn, job_id: str, summary: str) -> None:
    conn.execute(
        "UPDATE analysis_jobs SET error_message = ?, updated_at = ? WHERE id = ?",
        (summary, _now_iso(), job_id),
    )


# --------------- Atomic claim ---------------

def claim_job(
    conn, job_id: str, worker_id: str, lease_seconds: float
) -> bool:
    """Atomically claim a queued job.

    Returns True if the claim succeeded (row was updated), False otherwise.
    """
    now = _now_iso()
    lease = time.strftime(
        "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
    )
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET status = 'running',
               worker_id = ?,
               lease_expires_at = ?,
               started_at = COALESCE(started_at, ?),
               updated_at = ?
           WHERE id = ? AND status = 'queued'""",
        (worker_id, lease, now, now, job_id),
    )
    return cur.rowcount > 0


def renew_lease(conn, job_id: str, worker_id: str, lease_seconds: float) -> bool:
    """Extend the lease if the job is still running and owned by this worker."""
    lease = time.strftime(
        "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
    )
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET lease_expires_at = ?, updated_at = ?
           WHERE id = ? AND status = 'running' AND worker_id = ?""",
        (lease, _now_iso(), job_id, worker_id),
    )
    return cur.rowcount > 0


def claim_expired_job(conn, worker_id: str, lease_seconds: float) -> Optional[str]:
    """Claim any queued job, or reclaim an expired running job.

    Returns the claimed job_id or None.
    """
    now = _now_iso()
    lease = time.strftime(
        "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
    )

    # Try to claim a queued job first.
    row = conn.execute(
        "SELECT id FROM analysis_jobs WHERE status = 'queued' "
        "ORDER BY created_at LIMIT 1"
    ).fetchone()
    if row:
        job_id = row["id"]
        cur = conn.execute(
            """UPDATE analysis_jobs
               SET status = 'running',
                   worker_id = ?,
                   lease_expires_at = ?,
                   started_at = COALESCE(started_at, ?),
                   updated_at = ?
               WHERE id = ? AND status = 'queued'""",
            (worker_id, lease, now, now, job_id),
        )
        if cur.rowcount > 0:
            return job_id

    # Try to reclaim an expired running job.
    row = conn.execute(
        "SELECT id FROM analysis_jobs "
        "WHERE status = 'running' AND lease_expires_at < ? "
        "ORDER BY created_at LIMIT 1",
        (now,),
    ).fetchone()
    if row:
        job_id = row["id"]
        cur = conn.execute(
            """UPDATE analysis_jobs
               SET worker_id = ?, lease_expires_at = ?, updated_at = ?
               WHERE id = ? AND status = 'running' AND lease_expires_at < ?""",
            (worker_id, lease, _now_iso(), job_id, now),
        )
        if cur.rowcount > 0:
            return job_id

    return None


# --------------- Chunk CRUD ---------------

def get_chunks(
    conn, job_id: str, *, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM analysis_job_chunks WHERE job_id = ?"
    params: list = [job_id]
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY chunk_index"
    return [_chunk_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]


def get_pending_chunks(conn, job_id: str) -> List[Dict[str, Any]]:
    return get_chunks(conn, job_id, status="pending")


def get_failed_chunks(conn, job_id: str) -> List[Dict[str, Any]]:
    return get_chunks(conn, job_id, status="failed")


def update_chunk_status(
    conn,
    chunk_id: str,
    status: str,
    *,
    result: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    retry_count: Optional[int] = None,
) -> None:
    """Update chunk status. chunk_id format: '{job_id}:c{chunk_index}'."""
    parts = chunk_id.split(":c")
    if len(parts) == 2:
        job_id, chunk_index = parts[0], int(parts[1])
    else:
        return

    sets = ["status = ?", "attempts = attempts + 1"]
    params: list = [status]
    if error is not None:
        sets.append("error_message = ?")
        params.append(error)
    if result is not None:
        sets.append("output_hash = ?")
        params.append(json.dumps(result, ensure_ascii=False)[:64])
    sets.append("finished_at = ?")
    params.append(_now_iso())
    params.extend([job_id, chunk_index])
    conn.execute(
        f"UPDATE analysis_job_chunks SET {', '.join(sets)} "
        "WHERE job_id = ? AND chunk_index = ?",
        params,
    )


def count_chunks_by_status(conn, job_id: str) -> Dict[str, int]:
    """Return {pending: N, running: N, succeeded: N, failed: N}."""
    rows = conn.execute(
        "SELECT status, COUNT(*) as cnt FROM analysis_job_chunks "
        "WHERE job_id = ? GROUP BY status",
        (job_id,),
    ).fetchall()
    counts = {"pending": 0, "running": 0, "succeeded": 0, "failed": 0}
    for r in rows:
        counts[r["status"]] = r["cnt"]
    return counts


def active_legacy_tasks_exist(conn, project_id: str) -> bool:
    """Pre-Task-12 cross-engine mutex: check if old tasks table has active rows."""
    try:
        row = conn.execute(
            "SELECT 1 FROM tasks WHERE project_id = ? "
            "AND status IN ('queued','running','paused') LIMIT 1",
            (project_id,),
        ).fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False


# --------------- Class-based API (for result_service.py) ---------------

class JobRepository:
    """Low-level DB operations for analysis jobs.

    Works with platform_schema tables.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create_job(self, project_id: str, *, total_chunks: int = 0,
                   profile: str = "default", model_id: str = "",
                   prompt_version: str = "", input_hash: str = "",
                   options_json: str = "{}", external_ref: str | None = None) -> str:
        job_id = _new_id()
        now = _now_iso()
        self.conn.execute(
            "INSERT INTO analysis_jobs "
            "(id, project_id, status, profile, model_id, prompt_version, "
            "input_hash, options_json, external_ref, total_chunks, "
            "created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, project_id, "queued", profile, model_id, prompt_version,
             input_hash, options_json, external_ref, total_chunks, now, now),
        )
        return job_id

    def get_job(self, job_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM analysis_jobs WHERE id=?", (job_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_status(self, job_id: str, status: str, **kwargs):
        sets = ["status=?", "updated_at=?"]
        params = [status, _now_iso()]
        for col in ("started_at", "finished_at", "error_code", "error_message",
                     "result_set_id", "worker_id", "lease_expires_at",
                     "completed_chunks", "total_chunks"):
            if col in kwargs:
                sets.append(f"{col}=?")
                params.append(kwargs[col])
        params.append(job_id)
        self.conn.execute(
            f"UPDATE analysis_jobs SET {', '.join(sets)} WHERE id=?", params
        )

    def claim_job(self, job_id: str, worker_id: str, lease_seconds: int = 45) -> bool:
        now = _now_iso()
        lease = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
        )
        cur = self.conn.execute(
            "UPDATE analysis_jobs SET status='running', worker_id=?, "
            "lease_expires_at=?, started_at=COALESCE(started_at, ?), updated_at=? "
            "WHERE id=? AND status='queued'",
            (worker_id, lease, now, now, job_id),
        )
        return cur.rowcount > 0

    def renew_lease(self, job_id: str, worker_id: str, lease_seconds: int = 45) -> bool:
        lease = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
        )
        cur = self.conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at=?, updated_at=? "
            "WHERE id=? AND worker_id=? AND status='running'",
            (lease, _now_iso(), job_id, worker_id),
        )
        return cur.rowcount > 0

    def expire_stale_jobs(self, grace_seconds: int = 60) -> list[str]:
        cutoff = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - grace_seconds)
        )
        rows = self.conn.execute(
            "SELECT id FROM analysis_jobs "
            "WHERE status='running' AND lease_expires_at<?",
            (cutoff,),
        ).fetchall()
        ids = [r["id"] for r in rows]
        for jid in ids:
            self.conn.execute(
                "UPDATE analysis_jobs SET status='queued', worker_id=NULL, "
                "lease_expires_at=NULL, updated_at=? WHERE id=?",
                (_now_iso(), jid),
            )
        return ids

    def insert_chunks(self, job_id: str, total: int):
        for i in range(total):
            self.conn.execute(
                "INSERT OR IGNORE INTO analysis_job_chunks "
                "(job_id, chunk_index, status) VALUES (?,?,'pending')",
                (job_id, i),
            )

    def mark_chunk(self, job_id: str, chunk_index: int, status: str,
                   error_code: str = "", error_message: str = ""):
        now = _now_iso()
        self.conn.execute(
            "UPDATE analysis_job_chunks SET status=?, attempts=attempts+1, "
            "error_code=?, error_message=?, finished_at=? "
            "WHERE job_id=? AND chunk_index=?",
            (status, error_code, error_message, now, job_id, chunk_index),
        )

    def count_chunk_status(self, job_id: str) -> dict:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) as cnt FROM analysis_job_chunks "
            "WHERE job_id=? GROUP BY status", (job_id,)
        ).fetchall()
        return {r["status"]: r["cnt"] for r in rows}

    def get_pending_chunks(self, job_id: str) -> list[int]:
        rows = self.conn.execute(
            "SELECT chunk_index FROM analysis_job_chunks "
            "WHERE job_id=? AND status IN ('pending','failed') "
            "ORDER BY chunk_index", (job_id,)
        ).fetchall()
        return [r["chunk_index"] for r in rows]

    def upsert_draft_entity(self, job_id: str, entity_key: str, payload: dict):
        self.conn.execute(
            "INSERT INTO analysis_draft_entities (job_id, entity_key, payload_json) "
            "VALUES (?,?,?) "
            "ON CONFLICT(job_id, entity_key) DO UPDATE SET payload_json=excluded.payload_json",
            (job_id, entity_key, json.dumps(payload, ensure_ascii=False)),
        )

    def upsert_draft_relationship(self, job_id: str, relationship_key: str, payload: dict):
        self.conn.execute(
            "INSERT INTO analysis_draft_relationships (job_id, relationship_key, payload_json) "
            "VALUES (?,?,?) "
            "ON CONFLICT(job_id, relationship_key) DO UPDATE SET payload_json=excluded.payload_json",
            (job_id, relationship_key, json.dumps(payload, ensure_ascii=False)),
        )

    def get_draft_entities(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT entity_key, payload_json FROM analysis_draft_entities WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [{"entity_key": r["entity_key"], **json.loads(r["payload_json"])} for r in rows]

    def get_draft_relationships(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT relationship_key, payload_json FROM analysis_draft_relationships WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [{"relationship_key": r["relationship_key"], **json.loads(r["payload_json"])} for r in rows]

    def add_source_version(self, job_id: str, source_version_id: str, role: str = "primary"):
        self.conn.execute(
            "INSERT OR IGNORE INTO analysis_job_sources "
            "(job_id, source_version_id, role) VALUES (?,?,?)",
            (job_id, source_version_id, role),
        )

    def get_source_versions(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT source_version_id, role FROM analysis_job_sources WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [dict(r) for r in rows]
