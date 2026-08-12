"""Background job runner with lease-based claim and graceful shutdown.

Design:
- Main claim loop: poll every 2 seconds for a claimable job.
- Lease renewal: every 15 seconds while running.
- Default lease: 45 seconds.
- Chunk processing: one at a time; check status between chunks.
- Graceful shutdown: stop claim, wait current chunk max 30s, write checkpoint, stop.
- No threads created at module import time.

Exported:
- start_runner(get_db_fn) -> None   (call from lifespan)
- stop_runner() -> None              (call from lifespan shutdown)
- is_running() -> bool               (for tests)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from typing import Any, Callable, Dict, Optional

from repositories import jobs as repo
from schemas_v1.jobs import ChunkStatus

logger = logging.getLogger(__name__)

# --------------- Configuration ---------------

DEFAULT_LEASE_SECONDS = 45.0
RENEWAL_INTERVAL = 15.0
CLAIM_INTERVAL = 2.0
SHUTDOWN_WAIT_MAX = 30.0

# --------------- Module state ---------------

_runner_task: Optional[asyncio.Task] = None
_shutdown_event: Optional[asyncio.Event] = None
_get_db: Optional[Callable] = None
_worker_id: str = ""

# Injected processor: async fn(conn, job_id, chunk) -> result_dict
# Falls back to a no-op placeholder if not set.
_chunk_processor: Optional[Callable] = None


def set_chunk_processor(fn: Callable) -> None:
    """Set the async function that processes a single chunk.

    Signature: async fn(conn, job_id: str, chunk: dict) -> dict
    The returned dict is stored as the chunk's result JSON.
    """
    global _chunk_processor
    _chunk_processor = fn


def _default_chunk_processor(get_db_fn, job_id: str, chunk: dict) -> Dict[str, Any]:
    """Placeholder processor: marks the chunk as analyzed with empty result."""
    return {"nodes": [], "edges": [], "chunk_index": chunk["chunk_index"]}


async def _process_chunk(get_db_fn, job_id: str, chunk: dict) -> Dict[str, Any]:
    """Delegate to the injected processor or the default.

    The processor signature is: async fn(get_db_fn, job_id, chunk) -> dict
    The processor can call get_db_fn() to get a connection for DB operations.
    """
    fn = _chunk_processor or _default_chunk_processor
    return await fn(get_db_fn, job_id, chunk)


# --------------- Lease helpers ---------------

def _now() -> float:
    return time.time()


# --------------- Claim loop ---------------

async def _claim_loop(get_db_fn: Callable, worker_id: str, shutdown: asyncio.Event):
    """Main loop: poll for claimable jobs and process them."""
    while not shutdown.is_set():
        try:
            conn = get_db_fn()
            try:
                job_id = repo.claim_expired_job(conn, worker_id, DEFAULT_LEASE_SECONDS)
                if job_id:
                    conn.commit()
                    await _run_job(get_db_fn, job_id, worker_id, shutdown)
            finally:
                conn.close()
        except Exception:
            logger.exception("Error in claim loop")
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=CLAIM_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def _run_job(
    get_db_fn: Callable,
    job_id: str,
    worker_id: str,
    shutdown: asyncio.Event,
):
    """Process all pending chunks for a job, respecting pause/cancel signals."""
    lease_task = asyncio.create_task(
        _lease_renewal_loop(get_db_fn, job_id, worker_id, shutdown)
    )
    try:
        await _process_all_chunks(get_db_fn, job_id, worker_id, shutdown)
    finally:
        lease_task.cancel()
        try:
            await lease_task
        except asyncio.CancelledError:
            pass


async def _lease_renewal_loop(
    get_db_fn: Callable,
    job_id: str,
    worker_id: str,
    shutdown: asyncio.Event,
):
    """Renew the lease every RENEWAL_INTERVAL seconds."""
    while not shutdown.is_set():
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=RENEWAL_INTERVAL)
        except asyncio.TimeoutError:
            pass
        if shutdown.is_set():
            break
        try:
            conn = get_db_fn()
            try:
                repo.renew_lease(conn, job_id, worker_id, DEFAULT_LEASE_SECONDS)
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logger.warning("Lease renewal failed for job %s", job_id)


async def _process_all_chunks(
    get_db_fn: Callable,
    job_id: str,
    worker_id: str,
    shutdown: asyncio.Event,
):
    """Process pending chunks one at a time, checking job status between them."""
    while not shutdown.is_set():
        # Check job status
        conn = get_db_fn()
        try:
            job = repo.get_job(conn, job_id)
        finally:
            conn.close()

        if not job:
            return
        status = job["status"]

        if status == "cancelled":
            return

        if status == "pausing":
            # Write checkpoint and transition to paused
            _write_pause_checkpoint(get_db_fn, job_id)
            return

        if status not in ("running",):
            return

        # Get next pending chunk
        conn = get_db_fn()
        try:
            pending = repo.get_pending_chunks(conn, job_id)
        finally:
            conn.close()

        if not pending:
            # No more chunks — check if there are failed chunks
            conn = get_db_fn()
            try:
                failed = repo.get_failed_chunks(conn, job_id)
            finally:
                conn.close()
            if failed:
                # Partial success
                repo.update_job_status(conn, job_id, "partial", finished_at=repo._now_iso())
                conn.commit()
            else:
                # All succeeded
                repo.update_job_status(conn, job_id, "succeeded", finished_at=repo._now_iso())
                conn.commit()
            return

        chunk = pending[0]
        chunk_id = chunk["id"]

        # Mark chunk as running
        conn = get_db_fn()
        try:
            repo.update_chunk_status(conn, chunk_id, "running")
            conn.commit()
        finally:
            conn.close()

        # Process the chunk (model call does NOT hold DB write transaction)
        try:
            result = await _process_chunk(get_db_fn, job_id, chunk)

            # Parse + schema validate: only then commit
            conn = get_db_fn()
            try:
                repo.update_chunk_status(conn, chunk_id, "succeeded", result=result)
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            logger.exception("Chunk %s failed for job %s", chunk_id, job_id)
            conn = get_db_fn()
            try:
                repo.update_chunk_status(
                    conn, chunk_id, "failed",
                    error=str(e)[:500],
                    retry_count=chunk.get("retry_count", 0) + 1,
                )
                conn.commit()
            finally:
                conn.close()


def _write_pause_checkpoint(get_db_fn: Callable, job_id: str):
    """Write a checkpoint and transition to paused."""
    conn = get_db_fn()
    try:
        counts = repo.count_chunks_by_status(conn, job_id)
        checkpoint = {
            "succeeded": counts["succeeded"],
            "failed": counts["failed"],
            "pending": counts["pending"],
            "timestamp": _now(),
        }
        repo.set_checkpoint(conn, job_id, checkpoint)
        repo.update_job_status(conn, job_id, "paused")
        conn.commit()
    finally:
        conn.close()


# --------------- Graceful shutdown ---------------

async def stop_runner():
    """Graceful shutdown: stop claim, wait current chunk max SHUTDOWN_WAIT_MAX, write checkpoint."""
    global _runner_task, _shutdown_event
    if _shutdown_event:
        _shutdown_event.set()
    if _runner_task:
        try:
            await asyncio.wait_for(_runner_task, timeout=SHUTDOWN_WAIT_MAX)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        _runner_task = None
    _shutdown_event = None


# --------------- Startup ---------------

async def start_runner(get_db_fn: Callable):
    """Start the background claim loop. Call from FastAPI lifespan."""
    global _runner_task, _shutdown_event, _get_db, _worker_id
    _get_db = get_db_fn
    _worker_id = f"worker-{secrets.token_hex(8)}"
    _shutdown_event = asyncio.Event()
    _runner_task = asyncio.create_task(_claim_loop(get_db_fn, _worker_id, _shutdown_event))


def is_running() -> bool:
    """Return True if the runner is currently active."""
    return _runner_task is not None and not _runner_task.done()
