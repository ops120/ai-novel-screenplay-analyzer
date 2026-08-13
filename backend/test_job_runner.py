"""Tests for the job runner (Task 9/10 integration).

Coverage:
  - Job claiming and lease renewal.
  - Chunk processing with mock executor.
  - State transitions: queued -> running -> succeeded.
  - Failed chunks result in partial/failed status.
  - Crash recovery: stale jobs can be reclaimed.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _get_test_conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _init_test_db(conn: sqlite3.Connection):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projects ("
        "id TEXT PRIMARY KEY, name TEXT, description TEXT NOT NULL DEFAULT ''"
        ")"
    )
    from platform_schema import init_platform_schema
    init_platform_schema(conn)
    from repositories.sources import init_sources_schema
    init_sources_schema(conn)


class FakeNode:
    def __init__(self, id, label, sect=None, chapter=""):
        self.id = id
        self.label = label
        self.sect = sect
        self.chapter = chapter


class FakeResponse:
    def __init__(self, nodes=None, edges=None):
        self.nodes = nodes or []
        self.edges = edges or []


class JobRunnerTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        self._tmp.close()
        self.db_path = self._tmp.name
        self.conn = _get_test_conn(self.db_path)
        _init_test_db(self.conn)
        self.project_id = "proj_runner_001"
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?,?)",
            (self.project_id, "Runner Test"),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        try:
            os.unlink(self.db_path)
        except OSError:
            pass

    def _create_job(self, total_chunks: int = 3) -> str:
        from repositories.jobs import JobRepository
        repo = JobRepository(self.conn)
        job_id = repo.create_job(
            self.project_id,
            total_chunks=total_chunks,
            profile="test",
            model_id="test_model",
            prompt_version="v1",
            input_hash="test_hash",
            options_json=json.dumps({"chunk_size": 1000}),
        )
        repo.insert_chunks(job_id, total_chunks)
        self.conn.commit()
        return job_id

    def test_job_runner_processes_all_chunks(self):
        from job_runner import JobRunner
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=3)

        call_log = []
        def executor(jid, idx, text):
            call_log.append(idx)
            return FakeResponse(
                nodes=[FakeNode(f"n{idx}", f"Entity_{idx}", sect="person")],
                edges=[],
            )

        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, executor)

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(sorted(call_log), [0, 1, 2])

        # Verify job status in DB
        repo = JobRepository(self.conn)
        job = repo.get_job(job_id)
        self.assertEqual(job["status"], "succeeded")

    def test_job_runner_with_all_failures(self):
        from job_runner import JobRunner
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=2)

        def failing_executor(jid, idx, text):
            raise ValueError(f"LLM error chunk {idx}")

        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, failing_executor)

        self.assertIn(result["status"], ("partial", "failed"))
        self.assertIsNone(result["result_set_id"])

        repo = JobRepository(self.conn)
        job = repo.get_job(job_id)
        self.assertIn(job["status"], ("partial", "failed"))

    def test_job_runner_partial_failure(self):
        from job_runner import JobRunner

        job_id = self._create_job(total_chunks=3)

        def mixed_executor(jid, idx, text):
            if idx == 1:
                raise RuntimeError("chunk 1 fails")
            return FakeResponse(
                nodes=[FakeNode(f"n{idx}", f"Entity_{idx}", sect="person")],
                edges=[],
            )

        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, mixed_executor)

        # With 2/3 succeeded, 1 failed, should be partial
        self.assertIn(result["status"], ("partial", "failed"))

    def test_job_runner_stores_draft_entities(self):
        from job_runner import JobRunner
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=1)

        def executor(jid, idx, text):
            return FakeResponse(
                nodes=[
                    FakeNode("han_li", "Han Li", sect="person"),
                    FakeNode("nan_gong", "Nan Gong Wan", sect="person"),
                ],
                edges=[],
            )

        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, executor)
        self.assertEqual(result["status"], "succeeded")

        repo = JobRepository(self.conn)
        entities = repo.get_draft_entities(job_id)
        self.assertEqual(len(entities), 2)
        names = {e["name"] for e in entities}
        self.assertIn("Han Li", names)
        self.assertIn("Nan Gong Wan", names)

    def test_job_runner_deduplicates_entity_by_label(self):
        from job_runner import JobRunner
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=2)

        def executor(jid, idx, text):
            # Both chunks return the same entity label
            return FakeResponse(
                nodes=[FakeNode(f"id_{idx}", "Same Character", sect="person")],
                edges=[],
            )

        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, executor)
        self.assertEqual(result["status"], "succeeded")

        repo = JobRepository(self.conn)
        entities = repo.get_draft_entities(job_id)
        # Should be deduplicated to one entity
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["name"], "Same Character")

    def test_job_runner_claim_prevents_double_claim(self):
        from job_runner import JobRunner
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=1)

        # First runner claims
        runner1 = JobRunner(self.conn)
        # Manually claim to simulate
        repo = JobRepository(self.conn)
        self.assertTrue(repo.claim_job(job_id, "worker_1"))

        # Second runner should fail to claim
        self.assertFalse(repo.claim_job(job_id, "worker_2"))

    def test_job_runner_stale_job_recovery(self):
        from repositories.jobs import JobRepository

        job_id = self._create_job(total_chunks=1)
        repo = JobRepository(self.conn)

        # Claim with a very short lease
        repo.claim_job(job_id, "stale_worker", lease_seconds=0)
        self.conn.commit()

        # Force the lease to be expired
        import time
        past = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 120)
        )
        self.conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at=? WHERE id=?",
            (past, job_id),
        )
        self.conn.commit()

        # Expire stale jobs
        expired = repo.expire_stale_jobs(grace_seconds=1)
        self.assertIn(job_id, expired)

        # Job should be back to queued
        job = repo.get_job(job_id)
        self.assertEqual(job["status"], "queued")

        # Now it can be claimed again
        self.assertTrue(repo.claim_job(job_id, "new_worker"))


if __name__ == "__main__":
    unittest.main()
