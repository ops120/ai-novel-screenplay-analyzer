"""Job runner — drives analysis jobs through chunk processing and result publishing.

This module bridges the existing task_engine (chunk-level processing) with the
new result publishing pipeline. After all chunks complete (or on partial/failed
completion), it calls result_service to atomically publish immutable result sets.

Design:
  - Each job is claimed by a worker via lease.
  - Chunks are processed one at a time (or concurrently within the same job).
  - On completion, the runner calls publish_result in a BEGIN IMMEDIATE tx.
  - If publishing fails, the job transitions to 'failed' and the tx rolls back.
"""

import json
import secrets
import sqlite3
import time

from db import get_connection
from repositories.jobs import JobRepository
from repositories.results import ResultRepository
from services.result_service import (
    merge_chunk_into_drafts,
    publish_result,
    QualityGateError,
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _worker_id() -> str:
    return "w_" + secrets.token_hex(8)


class JobRunner:
    """Processes analysis jobs: claim, run chunks, publish results."""

    def __init__(self, conn: sqlite3.Connection | None = None):
        self._conn = conn
        self._worker = _worker_id()

    def _get_conn(self) -> sqlite3.Connection:
        return self._conn or get_connection()

    def run_job(self, job_id: str, chunk_executor) -> dict:
        """Execute a full job lifecycle.

        chunk_executor(job_id, chunk_index, chunk_text) -> AnalyzeResponse
          A callable that processes one chunk and returns the analysis result.
          This is typically backed by the LLM or a mock for testing.

        Returns {"status": str, "result_set_id": str|None, "version_no": int|None}.
        """
        conn = self._get_conn()
        try:
            repo = JobRepository(conn)

            # 1. Claim the job
            if not repo.claim_job(job_id, self._worker):
                return {"status": "claim_failed", "result_set_id": None, "version_no": None}

            # 2. Get job info
            job = repo.get_job(job_id)
            if not job:
                return {"status": "not_found", "result_set_id": None, "version_no": None}

            project_id = job["project_id"]
            total_chunks = job["total_chunks"]
            chunk_size = job.get("options_json", "{}")
            if isinstance(chunk_size, str):
                try:
                    opts = json.loads(chunk_size)
                    chunk_size = opts.get("chunk_size", 0)
                except (json.JSONDecodeError, TypeError):
                    chunk_size = 0

            # 3. Process each pending chunk
            pending = repo.get_pending_chunks(job_id)
            for chunk_idx in pending:
                # Renew lease periodically
                repo.renew_lease(job_id, self._worker)

                try:
                    response = chunk_executor(job_id, chunk_idx, "")
                    if response is not None:
                        merge_chunk_into_drafts(conn, job_id, chunk_idx, response)
                        repo.mark_chunk(job_id, chunk_idx, "succeeded")
                    else:
                        repo.mark_chunk(job_id, chunk_idx, "succeeded")
                except Exception as e:
                    repo.mark_chunk(
                        job_id, chunk_idx, "failed",
                        error_code=type(e).__name__,
                        error_message=str(e)[:300],
                    )

                conn.commit()

            # 4. Publish results atomically
            return self._publish_results(conn, job_id, project_id, job)

        except Exception as e:
            # Mark job as failed on unexpected error
            try:
                repo = JobRepository(conn)
                repo.update_status(
                    job_id, "failed",
                    finished_at=_now_iso(),
                    error_code=type(e).__name__,
                    error_message=str(e)[:300],
                )
                conn.commit()
            except Exception:
                pass
            return {"status": "failed", "result_set_id": None, "version_no": None}

    def _publish_results(self, conn: sqlite3.Connection, job_id: str,
                         project_id: str, job: dict) -> dict:
        """Publish results in a single transaction."""
        try:
            # BEGIN IMMEDIATE is handled by the connection's isolation_level
            # (which is None, meaning autocommit; we need explicit BEGIN)
            conn.execute("BEGIN IMMEDIATE")

            opts = {}
            try:
                opts = json.loads(job.get("options_json", "{}"))
            except (json.JSONDecodeError, TypeError):
                pass

            result = publish_result(
                conn, job_id, project_id,
                profile=job.get("profile", "default"),
                model_id=job.get("model_id", ""),
                prompt_version=job.get("prompt_version", ""),
                input_hash=job.get("input_hash", ""),
                chunk_size=opts.get("chunk_size", 0),
                total_chunks=job.get("total_chunks", 0),
            )

            conn.commit()
            return result

        except QualityGateError as e:
            conn.rollback()
            # Quality gate failure: mark as failed, don't pollute previous result
            repo = JobRepository(conn)
            repo.update_status(
                job_id, "failed",
                finished_at=_now_iso(),
                error_code=e.code,
                error_message=e.message,
            )
            conn.commit()
            return {"status": "failed", "result_set_id": None, "version_no": None}

        except Exception as e:
            conn.rollback()
            repo = JobRepository(conn)
            repo.update_status(
                job_id, "failed",
                finished_at=_now_iso(),
                error_code="PUBLISH_ERROR",
                error_message=str(e)[:300],
            )
            conn.commit()
            return {"status": "failed", "result_set_id": None, "version_no": None}
