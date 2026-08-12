"""Minimal job runner for analysis_jobs (platform state).

Claims analysis_jobs, processes chunks via task_engine's worker pool,
and publishes results when complete. Only v1 runner can claim jobs.
"""

import asyncio
import json
import time
import threading
from typing import Optional


LEASE_SECONDS = 45
RENEWAL_SECONDS = 15


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def claim_job(conn, job_id: str, worker_id: str) -> bool:
    """Atomically claim a queued job. Returns True if claimed.
    Uses a short transaction to set worker_id, lease, and status=running."""
    now = _now_iso()
    lease = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + LEASE_SECONDS))
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET status='running', worker_id=?, lease_expires_at=?, started_at=?, updated_at=?
           WHERE id=? AND status='queued'""",
        (worker_id, lease, now, now, job_id),
    )
    conn.commit()
    return cur.rowcount > 0


def release_job(conn, job_id: str, status: str, error_message: str = ""):
    """Release a job with final status."""
    now = _now_iso()
    conn.execute(
        """UPDATE analysis_jobs
           SET status=?, worker_id=NULL, lease_expires_at=NULL,
               error_message=?, finished_at=?, updated_at=?
           WHERE id=?""",
        (status, error_message, now, now, job_id),
    )
    conn.commit()


def renew_lease(conn, job_id: str, worker_id: str) -> bool:
    """Renew the lease for a running job. Returns True if renewed."""
    lease = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + LEASE_SECONDS))
    cur = conn.execute(
        """UPDATE analysis_jobs
           SET lease_expires_at=?, updated_at=?
           WHERE id=? AND worker_id=? AND status='running'""",
        (lease, _now_iso(), job_id, worker_id),
    )
    conn.commit()
    return cur.rowcount > 0
