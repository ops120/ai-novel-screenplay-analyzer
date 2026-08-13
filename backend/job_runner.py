"""Minimal job runner for analysis_jobs (platform state).

Claims analysis_jobs, processes chunks via task_engine's worker pool,
and publishes results when complete. Only v1 runner can claim jobs.
"""

import asyncio
import json
import time
import threading
from typing import Callable, Optional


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


class JobRunner:
    """Orchestrates job claiming, chunk processing, and result publishing."""

    def __init__(self, conn):
        self.conn = conn

    def run_job(self, job_id: str, executor) -> dict:
        """Run a job end-to-end.

        Args:
            job_id: The analysis job to run.
            executor: Callable(job_id, chunk_index, chunk_text) -> response
                      where response has .nodes and .edges attributes.

        Returns:
            dict with keys: status, result_set_id, version_no.
        """
        from repositories.jobs import JobRepository
        from services.result_service import merge_chunk_into_drafts, publish_result

        repo = JobRepository(self.conn)
        job = repo.get_job(job_id)
        if not job:
            return {"status": "not_found", "result_set_id": None, "version_no": None}

        project_id = job["project_id"]

        # Claim the job
        claimed = repo.claim_job(job_id, "default_worker")
        if not claimed:
            return {"status": "already_claimed", "result_set_id": None, "version_no": None}
        self.conn.commit()

        # Process each pending chunk
        pending = repo.get_pending_chunks(job_id)
        for idx in pending:
            try:
                text = ""  # chunk text loaded externally
                response = executor(job_id, idx, text)
                merge_chunk_into_drafts(self.conn, job_id, idx, response)
                repo.mark_chunk(job_id, idx, "succeeded")
                self.conn.commit()
            except Exception as e:
                repo.mark_chunk(job_id, idx, "failed", error_message=str(e))
                self.conn.commit()

        # Publish results (quality gates + atomic write)
        opts = json.loads(job.get("options_json") or "{}")
        try:
            result = publish_result(
                self.conn, job_id, project_id,
                profile=job.get("profile", "default"),
                model_id=job.get("model_id", ""),
                prompt_version=job.get("prompt_version", ""),
                input_hash=job.get("input_hash", ""),
                chunk_size=opts.get("chunk_size", 0),
                total_chunks=job.get("total_chunks", 0),
            )
            self.conn.commit()
            return result
        except Exception:
            # Quality gate or publish failure — mark job as failed
            repo.update_status(job_id, "failed",
                               error_message="Publish failed (quality gate or error)")
            self.conn.commit()
            return {"status": "failed", "result_set_id": None, "version_no": None}


# ---------------------------------------------------------------------------
# Worker loop (v1 job consumer)
#
# Started by main.py lifespan. Polls the analysis_jobs queue, claims one
# queued job at a time, runs it with the injected executor, then moves on.
# The executor is injected so job_runner never imports main (Task 8 rule).
# ---------------------------------------------------------------------------

def run_worker_once(conn, executor: Callable, worker_id: str = "v1_worker") -> Optional[str]:
    """Claim and run one queued job. Returns the job id, or None if queue empty."""
    row = conn.execute(
        "SELECT id FROM analysis_jobs WHERE status='queued' "
        "ORDER BY created_at ASC, id ASC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    job_id = row["id"]
    runner = JobRunner(conn)
    try:
        runner.run_job(job_id, executor)
    except Exception as e:
        print(f"warn: worker run_job({job_id}) failed: {e}", flush=True)
        try:
            release_job(conn, job_id, "failed", error_message=str(e)[:300])
        except Exception:
            pass
    return job_id


def start_worker(executor: Callable, get_conn: Callable,
                 poll_interval: float = 2.0,
                 stop_event: Optional[threading.Event] = None):
    """Start the v1 job-consumer loop in a daemon thread.

    Args:
        executor: sync callable(job_id, chunk_index, chunk_text) -> response
                  with .nodes/.edges (injected by main.py).
        get_conn: callable returning a configured sqlite connection.
        poll_interval: seconds between queue polls.
        stop_event: optional external stop event (shutdown uses it).

    Returns (thread, stop_event).
    """
    stop = stop_event or threading.Event()

    def _loop():
        while not stop.is_set():
            conn = None
            try:
                conn = get_conn()
                run_worker_once(conn, executor)
            except Exception as e:
                print(f"warn: v1 worker loop error: {e}", flush=True)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            stop.wait(poll_interval)

    t = threading.Thread(target=_loop, name="v1-job-worker", daemon=True)
    t.start()
    return t, stop
