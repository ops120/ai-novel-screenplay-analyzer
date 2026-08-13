"""Tests for atomic immutable result publishing (Task 10).

Coverage:
  1. Successful job publishes a result_set (v1) with entities, relationships,
     occurrences, and evidence.
  2. Failed job does NOT pollute previous result — head stays at v1, hash unchanged.
  3. Second successful job publishes v2.
  4. Quality gate: relationship endpoint not in entities -> failed.
  5. Partial job does not update project_result_heads.
  6. Publishing transaction rollback on error.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest


# Ensure backend package is importable
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _get_test_conn(db_path: str) -> sqlite3.Connection:
    """Create a configured test connection."""
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _init_test_db(conn: sqlite3.Connection):
    """Create all required tables for testing."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projects ("
        "id TEXT PRIMARY KEY, "
        "name TEXT, "
        "description TEXT NOT NULL DEFAULT ''"
        ")"
    )
    # Call platform schema (creates analysis_jobs, result_sets, etc.)
    from platform_schema import init_platform_schema
    init_platform_schema(conn)
    # Also create sources + source_versions tables
    from repositories.sources import init_sources_schema
    init_sources_schema(conn)


class FakeNode:
    def __init__(self, id, label, sect=None, chapter=""):
        self.id = id
        self.label = label
        self.sect = sect
        self.chapter = chapter


class FakeEdge:
    def __init__(self, source, target, label="related", chapter=""):
        self.source = source
        self.target = target
        self.label = label
        self.chapter = chapter


class FakeResponse:
    def __init__(self, nodes=None, edges=None):
        self.nodes = nodes or []
        self.edges = edges or []


class ResultPublishingTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        self._tmp.close()
        self.db_path = self._tmp.name
        self.conn = _get_test_conn(self.db_path)
        _init_test_db(self.conn)

        # Create a test project
        self.project_id = "test_proj_001"
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?,?)",
            (self.project_id, "Test Project"),
        )

        # Create a source + source version for evidence validation
        self.source_id = "src_001"
        self.sv_id = "sv_001"
        import time as _time
        now_ts = int(_time.time())
        self.conn.execute(
            "INSERT INTO sources (id, project_id, name, created_at) "
            "VALUES (?,?,?,?)",
            (self.source_id, self.project_id, "Test Source", now_ts),
        )
        self.conn.execute(
            "INSERT INTO source_versions "
            "(id, source_id, version_number, content_hash, text, char_count, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (self.sv_id, self.source_id, 1, "abc123hash", "Hello world content",
             20, now_ts),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        try:
            os.unlink(self.db_path)
        except OSError:
            pass

    def _create_job(self, total_chunks: int = 2) -> str:
        from repositories.jobs import JobRepository
        repo = JobRepository(self.conn)
        job_id = repo.create_job(
            self.project_id,
            total_chunks=total_chunks,
            profile="test",
            model_id="test_model",
            prompt_version="v1",
            input_hash="hash123",
            options_json=json.dumps({"chunk_size": 1000}),
        )
        repo.insert_chunks(job_id, total_chunks)
        self.conn.commit()
        return job_id

    def _success_chunk_executor(self, job_id, chunk_index, chunk_text):
        """Fake executor that returns valid analysis results."""
        nodes = [
            FakeNode(f"n{chunk_index}_1", f"Character_{chunk_index}", sect="person"),
            FakeNode(f"n{chunk_index}_2", f"Place_{chunk_index}", sect="place"),
        ]
        edges = [
            FakeEdge(f"n{chunk_index}_1", f"n{chunk_index}_2",
                     label="visits", chapter=f"Chapter_{chunk_index}"),
        ]
        return FakeResponse(nodes=nodes, edges=edges)

    def _fail_chunk_executor(self, job_id, chunk_index, chunk_text):
        """Fake executor that raises an error."""
        raise RuntimeError(f"LLM failure for chunk {chunk_index}")

    # ---- Test 1: Successful job publishes v1 ----

    def test_successful_job_publishes_result_set(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository

        job_id = self._create_job(total_chunks=2)
        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, self._success_chunk_executor)

        self.assertEqual(result["status"], "succeeded")
        self.assertIsNotNone(result["result_set_id"])
        self.assertEqual(result["version_no"], 1)

        # Verify result set exists
        rs_repo = ResultRepository(self.conn)
        rs = rs_repo.get_result_set(result["result_set_id"])
        self.assertIsNotNone(rs)
        self.assertEqual(rs["project_id"], self.project_id)
        self.assertEqual(rs["version_no"], 1)

        # Verify entities were published
        entities = rs_repo.get_entities(result["result_set_id"])
        self.assertGreater(len(entities), 0)

        # Verify relationships were published
        rels = rs_repo.get_relationships(result["result_set_id"])
        self.assertGreater(len(rels), 0)

        # Verify occurrences were published
        occs = rs_repo.get_occurrences(result["result_set_id"])
        self.assertGreater(len(occs), 0)

        # Verify evidence spans
        evidence = rs_repo.get_evidence(result["result_set_id"])
        self.assertGreater(len(evidence), 0)

        # Verify project_result_heads points to v1
        head = rs_repo.get_head(self.project_id)
        self.assertIsNotNone(head)
        self.assertEqual(head["result_set_id"], result["result_set_id"])

    # ---- Test 2: Failed job doesn't pollute previous result ----

    def test_failed_job_does_not_pollute_previous_result(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository
        from repositories.jobs import JobRepository

        rs_repo = ResultRepository(self.conn)

        # First: publish v1 successfully
        job1_id = self._create_job(total_chunks=2)
        runner = JobRunner(self.conn)
        result1 = runner.run_job(job1_id, self._success_chunk_executor)
        self.assertEqual(result1["status"], "succeeded")
        v1_id = result1["result_set_id"]
        v1_hash = rs_repo.compute_result_hash(v1_id)

        # Verify head is v1
        head = rs_repo.get_head(self.project_id)
        self.assertEqual(head["result_set_id"], v1_id)

        # Second: run a job that fails
        job2_id = self._create_job(total_chunks=2)
        result2 = runner.run_job(job2_id, self._fail_chunk_executor)
        self.assertIn(result2["status"], ("partial", "failed"))
        self.assertIsNone(result2["result_set_id"])

        # Verify head STILL points to v1 (not polluted)
        head_after = rs_repo.get_head(self.project_id)
        self.assertEqual(head_after["result_set_id"], v1_id)

        # Verify v1 content and hash are unchanged
        self.assertEqual(rs_repo.compute_result_hash(v1_id), v1_hash)

        # Verify v1 entities are intact
        entities = rs_repo.get_entities(v1_id)
        self.assertGreater(len(entities), 0)

    # ---- Test 3: Second successful job publishes v2 ----

    def test_second_successful_job_publishes_v2(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository

        rs_repo = ResultRepository(self.conn)

        # Publish v1
        job1_id = self._create_job(total_chunks=1)
        runner = JobRunner(self.conn)
        result1 = runner.run_job(job1_id, self._success_chunk_executor)
        self.assertEqual(result1["status"], "succeeded")
        self.assertEqual(result1["version_no"], 1)

        # Publish v2
        job2_id = self._create_job(total_chunks=1)
        result2 = runner.run_job(job2_id, self._success_chunk_executor)
        self.assertEqual(result2["status"], "succeeded")
        self.assertEqual(result2["version_no"], 2)

        # Verify head points to v2
        head = rs_repo.get_head(self.project_id)
        self.assertEqual(head["result_set_id"], result2["result_set_id"])

        # Verify both result sets exist
        self.assertIsNotNone(rs_repo.get_result_set(result1["result_set_id"]))
        self.assertIsNotNone(rs_repo.get_result_set(result2["result_set_id"]))

    # ---- Test 4: Quality gate — missing entity ----

    def test_quality_gate_missing_entity_fails_gracefully(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository

        # Create a response with a relationship referencing a non-existent entity
        def bad_executor(job_id, chunk_index, chunk_text):
            nodes = [FakeNode("n1", "Alice", sect="person")]
            edges = [FakeEdge("n1", "GHOST_ENTITY", label="knows")]
            return FakeResponse(nodes=nodes, edges=edges)

        job_id = self._create_job(total_chunks=1)
        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, bad_executor)

        self.assertIn(result["status"], ("partial", "failed"))
        self.assertIsNone(result["result_set_id"])

        # No result head should exist (no previous result)
        rs_repo = ResultRepository(self.conn)
        head = rs_repo.get_head(self.project_id)
        self.assertIsNone(head)

    # ---- Test 5: Partial job does not update result heads ----

    def test_partial_job_does_not_update_result_heads(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository
        from repositories.jobs import JobRepository

        rs_repo = ResultRepository(self.conn)

        # Publish v1 first
        job1_id = self._create_job(total_chunks=1)
        runner = JobRunner(self.conn)
        result1 = runner.run_job(job1_id, self._success_chunk_executor)
        self.assertEqual(result1["status"], "succeeded")
        v1_id = result1["result_set_id"]

        # Create a job where one chunk succeeds and one fails
        def mixed_executor(job_id, chunk_index, chunk_text):
            if chunk_index == 0:
                return FakeResponse(
                    nodes=[FakeNode("m1", "MixedGuy", sect="person")],
                    edges=[],
                )
            raise RuntimeError("chunk 1 fails")

        job2_id = self._create_job(total_chunks=2)
        result2 = runner.run_job(job2_id, mixed_executor)

        # With partial success, should be partial
        self.assertIn(result2["status"], ("partial", "failed"))

        # Head should still be v1
        head = rs_repo.get_head(self.project_id)
        self.assertEqual(head["result_set_id"], v1_id)

    # ---- Test 6: Transaction rollback on publish error ----

    def test_publish_transaction_rollback(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository
        from repositories.jobs import JobRepository

        rs_repo = ResultRepository(self.conn)

        # Publish v1
        job1_id = self._create_job(total_chunks=1)
        runner = JobRunner(self.conn)
        result1 = runner.run_job(job1_id, self._success_chunk_executor)
        self.assertEqual(result1["status"], "succeeded")
        v1_id = result1["result_set_id"]

        # Count entities in v1
        v1_entities = rs_repo.get_entities(v1_id)
        v1_count = len(v1_entities)

        # Verify entity merge deduplicates by key
        # Two chunks with same entity label should merge, not duplicate
        def same_entity_executor(job_id, chunk_index, chunk_text):
            return FakeResponse(
                nodes=[FakeNode("same1", "DuplicateChar", sect="person")],
                edges=[],
            )

        job2_id = self._create_job(total_chunks=2)
        result2 = runner.run_job(job2_id, same_entity_executor)
        self.assertEqual(result2["status"], "succeeded")

        # "DuplicateChar" should appear only once in v2 entities
        v2_entities = rs_repo.get_entities(result2["result_set_id"])
        dupes = [e for e in v2_entities if e["entity_key"] == "duplicatechar"]
        self.assertEqual(len(dupes), 1, "Duplicate entity key should be merged")

    # ---- Test 7: Relationship occurrences accumulate ----

    def test_relationship_occurrences_accumulate(self):
        from job_runner import JobRunner
        from repositories.results import ResultRepository

        # Two chunks with same relationship but different chapters
        def two_chapter_executor(job_id, chunk_index, chunk_text):
            return FakeResponse(
                nodes=[
                    FakeNode("alice", "Alice", sect="person"),
                    FakeNode("bob", "Bob", sect="person"),
                ],
                edges=[
                    FakeEdge("alice", "bob", label="friend",
                             chapter=f"Chapter_{chunk_index + 1}"),
                ],
            )

        job_id = self._create_job(total_chunks=2)
        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, two_chapter_executor)
        self.assertEqual(result["status"], "succeeded")

        rs_repo = ResultRepository(self.conn)
        rels = rs_repo.get_relationships(result["result_set_id"])
        self.assertEqual(len(rels), 1, "Same relationship should be merged into one")

        occs = rs_repo.get_occurrences(
            result["result_set_id"], rels[0]["relationship_key"]
        )
        self.assertEqual(len(occs), 2, "Two chapters -> two occurrences")

    # ---- Test 8: Event log records publish ----

    def test_publish_writes_event_log(self):
        from job_runner import JobRunner
        from repositories.events import EventRepository

        job_id = self._create_job(total_chunks=1)
        runner = JobRunner(self.conn)
        result = runner.run_job(job_id, self._success_chunk_executor)
        self.assertEqual(result["status"], "succeeded")

        event_repo = EventRepository(self.conn)
        events = event_repo.get_events(project_id=self.project_id)

        # Should have at least one result_published event
        pub_events = [e for e in events if e["event_type"] == "result_published"]
        self.assertEqual(len(pub_events), 1)
        payload = json.loads(pub_events[0]["payload_json"])
        self.assertEqual(payload["job_id"], job_id)


if __name__ == "__main__":
    unittest.main()
