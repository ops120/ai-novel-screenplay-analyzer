"""Job and chunk repository with lease management.

Tables:
  analysis_jobs   – durable job rows
  job_chunks      – per-chunk progress & result
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional


# --------------- Schema ---------------

def init_jobs_schema(conn) -> None:
    """Create analysis_jobs and job_chunks tables (idempotent)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_jobs (
            id                   TEXT PRIMARY KEY,
            source_version_ids   TEXT NOT NULL,
            profile              TEXT NOT NULL,
            model_id             TEXT NOT NULL,
            input_hash           TEXT NOT NULL,
            status               TEXT NOT NULL DEFAULT 'queued',
            worker_id            TEXT,
            lease_expires_at     REAL,
            options              TEXT NOT NULL DEFAULT '{}',
            external_ref         TEXT NOT NULL DEFAULT '',
            prompt_version       TEXT NOT NULL DEFAULT 'v1',
            total_chunks         INTEGER NOT NULL DEFAULT 0,
            checkpoint           TEXT,
            error_summary        TEXT,
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL,
            started_at           TEXT,
            finished_at          TEXT,
            paused_at            TEXT,
            resumed_at           TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS job_chunks (
            id            TEXT PRIMARY KEY,
            job_id        TEXT NOT NULL,
            chunk_index   INTEGER NOT NULL,
            status        TEXT NOT NULL DEFAULT 'pending',
            retry_count   INTEGER NOT NULL DEFAULT 0,
            result        TEXT,
            error         TEXT,
            FOREIGN KEY (job_id) REFERENCES analysis_jobs(id) ON DELETE CASCADE
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_chunks_job ON job_chunks(job_id, chunk_index)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_status ON analysis_jobs(status)"
    )


# --------------- Helpers ---------------

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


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
    d["source_version_ids"] = _parse_json(d.get("source_version_ids"), [])
    d["options"] = _parse_json(d.get("options"), {})
    d["checkpoint"] = _parse_json(d.get("checkpoint"), None)
    return d


def _chunk_row_to_dict(row) -> Dict[str, Any]:
    if row is None:
        return {}
    d = dict(row)
    d["result"] = _parse_json(d.get("result"), None)
    return d


# --------------- Job CRUD ---------------

def create_job(
    conn,
    *,
    job_id: str,
    source_version_ids: List[str],
    profile: str,
    model_id: str,
    input_hash: str,
    options: Dict[str, Any],
    external_ref: str,
    prompt_version: str,
    total_chunks: int,
) -> Dict[str, Any]:
    now = _now_iso()
    conn.execute(
        """INSERT INTO analysis_jobs
               (id, source_version_ids, profile, model_id, input_hash,
                status, options, external_ref, prompt_version,
                total_chunks, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)""",
        (
            job_id,
            json.dumps(source_version_ids, ensure_ascii=False),
            profile,
            model_id,
            input_hash,
            json.dumps(options, ensure_ascii=False),
            external_ref,
            prompt_version,
            total_chunks,
            now,
            now,
        ),
    )
    return get_job(conn, job_id)


def create_chunks(conn, job_id: str, chunk_count: int) -> None:
    """Bulk-insert chunk rows for a new job."""
    rows = []
    for i in range(chunk_count):
        rows.append((f"{job_id}:c{i}", job_id, i, "pending", 0, None, None))
    conn.executemany(
        "INSERT INTO job_chunks (id, job_id, chunk_index, status, retry_count, result, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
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
    conn.execute(
        "UPDATE analysis_jobs SET checkpoint = ?, updated_at = ? WHERE id = ?",
        (json.dumps(checkpoint, ensure_ascii=False), _now_iso(), job_id),
    )


def set_error_summary(conn, job_id: str, summary: str) -> None:
    conn.execute(
        "UPDATE analysis_jobs SET error_summary = ?, updated_at = ? WHERE id = ?",
        (summary, _now_iso(), job_id),
    )


# --------------- Atomic claim ---------------

def claim_job(
    conn, job_id: str, worker_id: str, lease_seconds: float
) -> bool:
    """Atomically claim a queued job.

    Returns True if the claim succeeded (row was updated), False otherwise.
    """
    now = time.time()
    expires = now + lease_seconds
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET status = 'running',
               worker_id = ?,
               lease_expires_at = ?,
               started_at = COALESCE(started_at, ?),
               updated_at = ?
           WHERE id = ? AND status = 'queued'""",
        (worker_id, expires, _now_iso(), _now_iso(), job_id),
    )
    return cur.rowcount > 0


def renew_lease(conn, job_id: str, worker_id: str, lease_seconds: float) -> bool:
    """Extend the lease if the job is still running and owned by this worker."""
    now = time.time()
    expires = now + lease_seconds
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET lease_expires_at = ?, updated_at = ?
           WHERE id = ? AND status = 'running' AND worker_id = ?""",
        (expires, _now_iso(), job_id, worker_id),
    )
    return cur.rowcount > 0


def claim_expired_job(conn, worker_id: str, lease_seconds: float) -> Optional[str]:
    """Claim any queued job, or reclaim an expired running job.

    Returns the claimed job_id or None.
    """
    now = time.time()
    expires = now + lease_seconds

    # Try to claim a queued job first.
    row = conn.execute(
        "SELECT id FROM analysis_jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1"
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
            (worker_id, expires, _now_iso(), _now_iso(), job_id),
        )
        if cur.rowcount > 0:
            return job_id

    # Try to reclaim an expired running job.
    row = conn.execute(
        """SELECT id FROM analysis_jobs
           WHERE status = 'running' AND lease_expires_at < ?
           ORDER BY created_at LIMIT 1""",
        (now,),
    ).fetchone()
    if row:
        job_id = row["id"]
        cur = conn.execute(
            """UPDATE analysis_jobs
               SET worker_id = ?, lease_expires_at = ?, updated_at = ?
               WHERE id = ? AND status = 'running' AND lease_expires_at < ?""",
            (worker_id, expires, _now_iso(), job_id, now),
        )
        if cur.rowcount > 0:
            return job_id

    return None


# --------------- Chunk CRUD ---------------

def get_chunks(
    conn, job_id: str, *, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM job_chunks WHERE job_id = ?"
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
    sets = ["status = ?"]
    params: list = [status]
    if result is not None:
        sets.append("result = ?")
        params.append(json.dumps(result, ensure_ascii=False))
    if error is not None:
        sets.append("error = ?")
        params.append(error)
    if retry_count is not None:
        sets.append("retry_count = ?")
        params.append(retry_count)
    params.append(chunk_id)
    conn.execute(
        f"UPDATE job_chunks SET {', '.join(sets)} WHERE id = ?", params
    )


def count_chunks_by_status(conn, job_id: str) -> Dict[str, int]:
    """Return {pending: N, running: N, succeeded: N, failed: N}."""
    rows = conn.execute(
        "SELECT status, COUNT(*) as cnt FROM job_chunks WHERE job_id = ? GROUP BY status",
        (job_id,),
    ).fetchall()
    counts = {"pending": 0, "running": 0, "succeeded": 0, "failed": 0}
    for r in rows:
        counts[r["status"]] = r["cnt"]
    return counts


def active_legacy_tasks_exist(conn, project_id: str) -> bool:
    """Pre-Task-12 cross-engine mutex: check if old tasks table has active rows."""
    row = conn.execute(
        "SELECT 1 FROM tasks WHERE project_id = ? AND status IN ('queued','running','paused') LIMIT 1",
        (project_id,),
    ).fetchone()
    return row is not None


def active_v1_jobs_exist(conn, project_id: str) -> bool:
    """Check if v1 analysis jobs exist for a project (for reverse mutex)."""
    # Since analysis_jobs doesn't have project_id directly, we check via external_ref
    # or source_version_ids. For now, check by profile matching project_id.
    row = conn.execute(
        "SELECT 1 FROM analysis_jobs WHERE external_ref = ? AND status IN ('queued','running','pausing','paused') LIMIT 1",
        (project_id,),
    ).fetchone()
    return row is not None
