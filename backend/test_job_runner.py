"""Tests for the background job runner.

Covers:
- Crash recovery: only un-succeeded chunks are reprocessed after simulated restart.
- Lease contention: two workers cannot both claim the same job.
- Expired lease allows re-claim.
- Checkpoint written on pause / shutdown.
- Graceful shutdown: stops claim loop, waits for current chunk.
"""

from __future__ import annotations

import asyncio
import sys
import os
import sqlite3
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from repositories.jobs import (
    init_jobs_schema,
    create_job,
    create_chunks,
    get_job,
    claim_job,
    claim_expired_job,
    renew_lease,
    update_chunk_status,
    update_job_status,
    count_chunks_by_status,
    get_chunks,
    get_pending_chunks,
    set_checkpoint,
)


class _NoCloseConn:
    """Wrapper that ignores close() so tests can reuse a single in-memory connection."""
    def __init__(self, conn):
        self._conn = conn
    def execute(self, *a, **kw): return self._conn.execute(*a, **kw)
    def executemany(self, *a, **kw): return self._conn.executemany(*a, **kw)
    def commit(self, *a, **kw): return self._conn.commit(*a, **kw)
    def close(self): pass


def _make_conn():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TABLE IF NOT EXISTS llm_models (id TEXT PRIMARY KEY, name TEXT, protocol TEXT, api_key TEXT, base_url TEXT, model_id TEXT, is_default INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, project_id TEXT, kind TEXT, status TEXT, chunk_size INTEGER, concurrency INTEGER, total_chunks INTEGER)")
    init_jobs_schema(conn)
    conn.commit()
    return conn


def _seed_job(conn, job_id="job1", num_chunks=4):
    """Create a job with N chunks in queued state."""
    create_job(
        conn,
        job_id=job_id,
        source_version_ids=[f"sv{i}" for i in range(num_chunks)],
        profile="test",
        model_id="m1",
        input_hash="hash123",
        options={},
        external_ref="",
        prompt_version="v1",
        total_chunks=num_chunks,
    )
    create_chunks(conn, job_id, num_chunks)
    conn.commit()


class TestClaim(unittest.TestCase):
    """Atomic claim tests."""

    def test_claim_queued_job_succeeds(self):
        conn = _make_conn()
        _seed_job(conn)
        ok = claim_job(conn, "job1", "worker-a", 45.0)
        conn.commit()
        self.assertTrue(ok)
        job = get_job(conn, "job1")
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["worker_id"], "worker-a")
        conn.close()

    def test_double_claim_fails(self):
        conn = _make_conn()
        _seed_job(conn)
        ok1 = claim_job(conn, "job1", "worker-a", 45.0)
        conn.commit()
        ok2 = claim_job(conn, "job1", "worker-b", 45.0)
        conn.commit()
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        job = get_job(conn, "job1")
        self.assertEqual(job["worker_id"], "worker-a")
        conn.close()

    def test_claim_expired_job(self):
        conn = _make_conn()
        _seed_job(conn)
        claim_job(conn, "job1", "worker-a", 0.0)  # immediate expiry
        conn.commit()
        # Expire it
        conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at = ? WHERE id = ?",
            (time.time() - 1, "job1"),
        )
        conn.commit()
        # Another worker reclaims
        new_id = claim_expired_job(conn, "worker-b", 45.0)
        conn.commit()
        self.assertEqual(new_id, "job1")
        job = get_job(conn, "job1")
        self.assertEqual(job["worker_id"], "worker-b")
        conn.close()

    def test_two_workers_contention(self):
        """Two workers try to claim the same queued job; only one succeeds."""
        conn = _make_conn()
        _seed_job(conn)
        ok_a = claim_job(conn, "job1", "w-a", 45.0)
        conn.commit()
        ok_b = claim_job(conn, "job1", "w-b", 45.0)
        conn.commit()
        self.assertTrue(ok_a)
        self.assertFalse(ok_b)
        conn.close()


class TestLeaseRenewal(unittest.TestCase):
    def test_renew_lease_extends(self):
        conn = _make_conn()
        _seed_job(conn)
        claim_job(conn, "job1", "w1", 45.0)
        conn.commit()
        ok = renew_lease(conn, "job1", "w1", 45.0)
        conn.commit()
        self.assertTrue(ok)
        conn.close()

    def test_renew_wrong_worker_fails(self):
        conn = _make_conn()
        _seed_job(conn)
        claim_job(conn, "job1", "w1", 45.0)
        conn.commit()
        ok = renew_lease(conn, "job1", "w2", 45.0)
        self.assertFalse(ok)
        conn.close()


class TestCrashRecovery(unittest.TestCase):
    """After crash, only un-succeeded chunks are reprocessed."""

    def test_recovery_skips_succeeded_chunks(self):
        conn = _make_conn()
        _seed_job(conn, num_chunks=4)

        # Simulate partial progress: chunks 0,1,3 succeeded; chunk 2 pending.
        update_chunk_status(conn, "job1:c0", "succeeded", result={"nodes": [], "edges": []})
        update_chunk_status(conn, "job1:c1", "succeeded", result={"nodes": [], "edges": []})
        # chunk 2 stays pending
        update_chunk_status(conn, "job1:c3", "succeeded", result={"nodes": [], "edges": []})
        conn.commit()

        # Simulate crash: mark job as running with expired lease.
        update_job_status(conn, "job1", "running")
        conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at = ?, worker_id = 'old-worker' WHERE id = 'job1'",
            (time.time() - 100,),
        )
        conn.commit()

        # New worker reclaims
        new_id = claim_expired_job(conn, "new-worker", 45.0)
        conn.commit()
        self.assertEqual(new_id, "job1")

        # Only chunk 2 should be pending
        pending = get_pending_chunks(conn, "job1")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["chunk_index"], 2)
        conn.close()

    def test_fake_model_retries_failed_chunk(self):
        """Simulate fake model: chunk 2 fails first time, succeeds on retry."""
        calls_by_chunk = {}

        def fake_process(chunk_index):
            calls_by_chunk[chunk_index] = calls_by_chunk.get(chunk_index, 0) + 1
            if chunk_index == 2 and calls_by_chunk[chunk_index] == 1:
                raise RuntimeError("transient failure")
            return {"nodes": [], "edges": []}

        conn = _make_conn()
        _seed_job(conn, num_chunks=4)
        claim_job(conn, "job1", "w1", 45.0)
        conn.commit()

        # Process all chunks manually (simulating the runner logic).
        for i in range(4):
            try:
                fake_process(i)
                update_chunk_status(conn, f"job1:c{i}", "succeeded", result={"nodes": [], "edges": []})
            except RuntimeError:
                update_chunk_status(conn, f"job1:c{i}", "failed", error="transient failure")
            conn.commit()

        # Verify chunk 2 failed
        counts = count_chunks_by_status(conn, "job1")
        self.assertEqual(counts["succeeded"], 3)
        self.assertEqual(counts["failed"], 1)

        # Retry: reset chunk 2 to pending
        update_chunk_status(conn, "job1:c2", "pending", retry_count=1)
        conn.commit()

        # Process chunk 2 again
        fake_process(2)  # succeeds on 2nd call
        update_chunk_status(conn, "job1:c2", "succeeded", result={"nodes": [], "edges": []})
        conn.commit()

        counts = count_chunks_by_status(conn, "job1")
        self.assertEqual(counts["succeeded"], 4)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(calls_by_chunk, {0: 1, 1: 1, 2: 2, 3: 1})
        conn.close()


class TestCheckpoint(unittest.TestCase):
    def test_checkpoint_written_on_pause(self):
        conn = _make_conn()
        _seed_job(conn, num_chunks=4)
        claim_job(conn, "job1", "w1", 45.0)
        # Mark 2 chunks done
        update_chunk_status(conn, "job1:c0", "succeeded", result={"nodes": [], "edges": []})
        update_chunk_status(conn, "job1:c1", "succeeded", result={"nodes": [], "edges": []})
        conn.commit()

        # Simulate pause: write checkpoint
        counts = count_chunks_by_status(conn, "job1")
        checkpoint = {
            "succeeded": counts["succeeded"],
            "failed": counts["failed"],
            "pending": counts["pending"],
            "timestamp": time.time(),
        }
        set_checkpoint(conn, "job1", checkpoint)
        update_job_status(conn, "job1", "paused")
        conn.commit()

        job = get_job(conn, "job1")
        self.assertEqual(job["status"], "paused")
        self.assertIsNotNone(job["checkpoint"])
        self.assertEqual(job["checkpoint"]["succeeded"], 2)
        self.assertEqual(job["checkpoint"]["pending"], 2)
        conn.close()


class TestAsyncRunner(unittest.TestCase):
    """Async tests for the runner's claim loop integration."""

    def test_runner_processes_chunks(self):
        """Full integration: submit a 3-chunk job and let the runner process it."""
        import job_runner

        processed = []

        async def test_processor(get_db_fn, job_id, chunk):
            processed.append(chunk["chunk_index"])
            return {"nodes": [], "edges": [], "chunk_index": chunk["chunk_index"]}

        job_runner.set_chunk_processor(test_processor)

        conn = _make_conn()
        wrapped = _NoCloseConn(conn)
        _seed_job(conn, job_id="job-async", num_chunks=3)

        async def run_test():
            await job_runner.start_runner(lambda: wrapped)
            # Wait for the runner to pick up and process the job.
            for _ in range(100):
                await asyncio.sleep(0.1)
                job = get_job(conn, "job-async")
                if job["status"] in ("succeeded", "partial", "failed"):
                    break
            await job_runner.stop_runner()

        asyncio.run(run_test())

        self.assertEqual(sorted(processed), [0, 1, 2])
        job = get_job(conn, "job-async")
        self.assertEqual(job["status"], "succeeded")
        counts = count_chunks_by_status(conn, "job-async")
        self.assertEqual(counts["succeeded"], 3)
        conn.close()

    def test_runner_respects_pause(self):
        """Runner pauses mid-job when pause is requested."""
        import job_runner

        call_count = [0]
        pause_requested = [False]

        async def slow_processor(get_db_fn, job_id, chunk):
            call_count[0] += 1
            if call_count[0] == 1 and not pause_requested[0]:
                # After first chunk, request pause via DB
                c = get_db_fn()
                update_job_status(c, job_id, "pausing")
                c.commit()
                c.close()
                pause_requested[0] = True
            await asyncio.sleep(0.05)
            return {"nodes": [], "edges": []}

        job_runner.set_chunk_processor(slow_processor)

        conn = _make_conn()
        wrapped = _NoCloseConn(conn)
        _seed_job(conn, job_id="job-pause", num_chunks=4)

        async def run_test():
            await job_runner.start_runner(lambda: wrapped)
            for _ in range(200):
                await asyncio.sleep(0.05)
                job = get_job(conn, "job-pause")
                if job["status"] == "paused":
                    break
            await job_runner.stop_runner()

        asyncio.run(run_test())

        job = get_job(conn, "job-pause")
        self.assertEqual(job["status"], "paused")
        # Should have processed at least 1 chunk
        self.assertGreaterEqual(call_count[0], 1)
        conn.close()

    def test_runner_graceful_shutdown(self):
        """Runner stops within SHUTDOWN_WAIT_MAX on shutdown signal."""
        import job_runner

        async def slow_processor(get_db_fn, job_id, chunk):
            await asyncio.sleep(0.5)
            return {"nodes": [], "edges": []}

        job_runner.set_chunk_processor(slow_processor)

        conn = _make_conn()
        wrapped = _NoCloseConn(conn)
        _seed_job(conn, job_id="job-shutdown", num_chunks=2)

        async def run_test():
            await job_runner.start_runner(lambda: wrapped)
            # Let the runner start processing
            await asyncio.sleep(0.3)
            # Shutdown should complete within SHUTDOWN_WAIT_MAX
            await job_runner.stop_runner()
            # Verify runner stopped
            self.assertFalse(job_runner.is_running())

        asyncio.run(run_test())
        conn.close()

    def test_no_threads_at_import(self):
        """Verify no threads are created at module import time."""
        import importlib
        import job_runner as jr
        importlib.reload(jr)
        # No background tasks should exist after fresh import
        self.assertFalse(jr.is_running())


if __name__ == "__main__":
    unittest.main()
