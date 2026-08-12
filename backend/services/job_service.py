"""Job service — business logic for analysis jobs (Task 9 prerequisite)."""

import sqlite3
from repositories.jobs import JobRepository


class JobService:
    """High-level job operations."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.repo = JobRepository(conn)

    def submit_job(self, project_id: str, *,
                   total_chunks: int = 0,
                   profile: str = "default",
                   model_id: str = "",
                   prompt_version: str = "",
                   input_hash: str = "",
                   options_json: str = "{}",
                   external_ref: str | None = None) -> str:
        """Create a new analysis job in queued state."""
        return self.repo.create_job(
            project_id,
            total_chunks=total_chunks,
            profile=profile,
            model_id=model_id,
            prompt_version=prompt_version,
            input_hash=input_hash,
            options_json=options_json,
            external_ref=external_ref,
        )

    def get_job_status(self, job_id: str) -> dict | None:
        job = self.repo.get_job(job_id)
        if not job:
            return None
        chunk_counts = self.repo.count_chunk_status(job_id)
        job["chunk_counts"] = chunk_counts
        return job

    def transition(self, job_id: str, new_status: str, **kwargs) -> bool:
        """Validate and apply a job status transition.

        Valid transitions:
          queued -> running | cancelled
          running -> pausing | succeeded | partial | failed | cancelled
          pausing -> paused | cancelled
          paused -> queued | cancelled
          partial -> queued
          failed -> queued
        """
        job = self.repo.get_job(job_id)
        if not job:
            return False
        current = job["status"]
        valid = {
            "queued": {"running", "cancelled"},
            "running": {"pausing", "succeeded", "partial", "failed", "cancelled"},
            "pausing": {"paused", "cancelled"},
            "paused": {"queued", "cancelled"},
            "partial": {"queued"},
            "failed": {"queued"},
        }
        if new_status not in valid.get(current, set()):
            return False
        self.repo.update_status(job_id, new_status, **kwargs)
        return True
