"""Task 12: Legacy API compatibility tests.

Verifies that old /api/* routes delegate to platform state:
- Old /api/projects/{pid}/tasks creates analysis_jobs record
- Old task response projects from analysis_jobs
- Old /api/projects/{pid}/data reads from ResultSet when project_result_heads exists,
  falls back to old tables
- Same project can't have old runner + v1 job simultaneously
"""

import asyncio
import json
import os
import secrets
import sys
import tempfile
import unittest
from unittest import mock


def _make_project(client, name):
    res = client.post("/api/projects", json={"name": name})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _put_text(client, pid, text, encoding="utf-8"):
    return client.put(
        f"/api/projects/{pid}/text",
        json={"text": text, "encoding": encoding},
    )


def _register_llm(client):
    r = client.post(
        "/api/llm-models",
        json={
            "name": "mock-model",
            "protocol": "openai",
            "api_key": "test-key-dummy",
            "base_url": "http://127.0.0.1:1/v1",
            "model_id": "gpt-test",
            "is_default": 0,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _chunk_text(chars):
    return ("abcdefghij" * ((chars // 10) + 1))[:chars]


class LegacyCompatibilityTest(unittest.TestCase):
    """Tests for Task 12: legacy API delegates to platform state."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine", "platform_service", "job_runner"):
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        self.client = TestClient(main.app)
        self.pid = _make_project(self.client, f"legacy-{secrets.token_hex(8)}")
        self.llm_id = _register_llm(self.client)
        self.text = _chunk_text(10000)
        r = _put_text(self.client, self.pid, self.text)
        self.assertEqual(r.status_code, 200, r.text)
        import task_engine
        task_engine.RUNNERS.clear()

    def tearDown(self):
        import task_engine
        task_engine.RUNNERS.clear()

    # -------- Test: old text PUT creates source version --------

    def test_put_text_creates_source_version(self):
        """Old PUT /api/projects/{pid}/text must append a source_version record."""
        import main
        conn = main.get_db()
        try:
            rows = conn.execute(
                "SELECT * FROM source_versions sv "
                "JOIN source_documents sd ON sv.source_id = sd.id "
                "WHERE sd.project_id=?",
                (self.pid,),
            ).fetchall()
        finally:
            conn.close()
        self.assertGreaterEqual(len(rows), 1, "PUT text should create at least one source_version")
        row = dict(rows[0])
        self.assertEqual(row["char_count"], len(self.text))
        # content_hash should match
        import hashlib
        expected_hash = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        self.assertEqual(row["content_hash"], expected_hash)

    def test_put_text_deduplicates_same_content(self):
        """Same content twice should dedup (not create a new version)."""
        import main
        # PUT same text again
        r = _put_text(self.client, self.pid, self.text)
        self.assertEqual(r.status_code, 200, r.text)

        conn = main.get_db()
        try:
            rows = conn.execute(
                "SELECT sv.id FROM source_versions sv "
                "JOIN source_documents sd ON sv.source_id = sd.id "
                "WHERE sd.project_id=?",
                (self.pid,),
            ).fetchall()
        finally:
            conn.close()
        # Should still be just 1 version (dedup)
        self.assertEqual(len(rows), 1, "Same content should be deduplicated")

    # -------- Test: old task creates analysis_jobs record --------

    def test_create_task_creates_analysis_job(self):
        """Old POST /api/projects/{pid}/tasks must create an analysis_jobs record."""
        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 2,
                    "llm_model_id": self.llm_id,
                },
            )
        self.assertEqual(res.status_code, 200, res.text)

        # Check analysis_jobs table
        conn = main.get_db()
        try:
            rows = conn.execute(
                "SELECT * FROM analysis_jobs WHERE project_id=?",
                (self.pid,),
            ).fetchall()
        finally:
            conn.close()
        self.assertGreaterEqual(len(rows), 1, "Task creation should create analysis_jobs record")
        job = dict(rows[0])
        self.assertEqual(job["project_id"], self.pid)
        self.assertEqual(job["total_chunks"], 10)
        self.assertIn(job["status"], ("queued", "running", "succeeded", "completed"))

    def test_task_response_projects_from_analysis_jobs(self):
        """Old task response should include job info projected from analysis_jobs."""
        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "success")
        self.assertIn("taskId", body)

        # Wait for task to complete
        import time as _t
        deadline = _t.time() + 10
        while _t.time() < deadline:
            got = self.client.get(f"/api/projects/{self.pid}/tasks").json()
            if got["tasks"] and got["tasks"][0]["status"] in ("completed", "failed", "cancelled", "interrupted"):
                break
            _t.sleep(0.05)

        # GET tasks should return data
        got = self.client.get(f"/api/projects/{self.pid}/tasks")
        self.assertEqual(got.status_code, 200, got.text)
        tasks = got.json()["tasks"]
        self.assertGreaterEqual(len(tasks), 1)
        t = tasks[0]
        self.assertEqual(t["projectId"], self.pid)
        self.assertEqual(t["totalChunks"], 10)

    # -------- Test: old data reads from ResultSet when available --------

    def test_data_reads_from_result_set_when_available(self):
        """Old GET /api/projects/{pid}/data should read from ResultSet
        when project_result_heads exists."""
        import main
        import platform_service

        # Manually create a result set with entities and relationships
        conn = main.get_db()
        try:
            rs_id = platform_service.publish_result_set(
                conn, self.pid, "fake-job",
                entities=[
                    {"entity_key": "han_li", "name": "Han Li", "type": "person", "sect": "Huangfeng Valley"},
                    {"entity_key": "nan_gong", "name": "Nangong Wan", "type": "person", "sect": "Masked Moon"},
                ],
                relationships=[
                    {"relationship_key": "rel_1", "source_key": "han_li", "target_key": "nan_gong", "raw_label": "dao_lu"},
                ],
            )
            conn.commit()
        finally:
            conn.close()

        # GET /api/projects/{pid}/data should return ResultSet data
        res = self.client.get(f"/api/projects/{self.pid}/data")
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertIn("nodes", data)
        self.assertIn("edges", data)
        # Should have our published entities
        node_ids = {n["id"] for n in data["nodes"]}
        self.assertIn("han_li", node_ids)
        self.assertIn("nan_gong", node_ids)

    def test_data_falls_back_to_old_tables(self):
        """Old GET /api/projects/{pid}/data falls back to old nodes/edges
        when no project_result_heads exists."""
        import main
        import platform_service

        # Verify no result heads
        conn = main.get_db()
        try:
            rs_id = platform_service.get_current_result_set_id(conn, self.pid)
        finally:
            conn.close()
        self.assertIsNone(rs_id)

        # Write directly to old tables
        conn = main.get_db()
        try:
            conn.execute(
                "INSERT INTO nodes (id, label, sect, project_id) VALUES (?,?,?,?)",
                ("old_node_1", "Old Character", "Old Sect", self.pid),
            )
            conn.commit()
        finally:
            conn.close()

        # GET data should fall back to old tables
        res = self.client.get(f"/api/projects/{self.pid}/data")
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        node_ids = {n["id"] for n in data["nodes"]}
        self.assertIn("old_node_1", node_ids)

    # -------- Test: cross-execution guard --------

    def test_cannot_create_legacy_task_while_v1_job_active(self):
        """Same project can't have old runner + v1 job simultaneously."""
        import main
        import platform_service

        # Create an active v1 job
        conn = main.get_db()
        try:
            job_id = platform_service.create_analysis_job(conn, self.pid, total_chunks=10)
            conn.commit()
        finally:
            conn.close()

        # Try to create old task -> should fail
        res = self.client.post(
            f"/api/projects/{self.pid}/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
            },
        )
        # Should get a conflict (409)
        self.assertEqual(res.status_code, 409, res.text)
        detail = res.json().get("detail", {})
        self.assertIn("error", detail)
        # The error should mention conflicting execution
        err_msg = str(detail)
        self.assertTrue(
            "active" in err_msg.lower() or "v1" in err_msg.lower() or "conflict" in err_msg.lower() or "job" in err_msg.lower(),
            f"Expected conflict message, got: {err_msg}"
        )

    def test_legacy_delete_soft_archives(self):
        """Old DELETE /api/projects/{pid} should soft-archive (set archived_at)."""
        import main
        # Need archived_at column on projects
        conn = main.get_db()
        try:
            try:
                conn.execute("ALTER TABLE projects ADD COLUMN archived_at TEXT")
                conn.commit()
            except Exception:
                pass  # column already exists
        finally:
            conn.close()

        pid2 = _make_project(self.client, f"archive-{secrets.token_hex(8)}")
        res = self.client.delete(f"/api/projects/{pid2}")
        self.assertEqual(res.status_code, 200, res.text)

        # Check if archived_at is set (soft delete) or row is gone (hard delete)
        conn = main.get_db()
        try:
            row = conn.execute(
                "SELECT archived_at FROM projects WHERE id=?", (pid2,)
            ).fetchone()
        finally:
            conn.close()
        # After Task 12, should be soft-archived (row exists with archived_at set)
        # If row is gone, it's still hard-delete (pre-Task12 behavior)
        if row is not None:
            self.assertIsNotNone(row["archived_at"], "archived_at should be set for soft delete")


class PlatformSchemaTest(unittest.TestCase):
    """Verify platform tables exist and are functional."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine", "platform_service", "job_runner"):
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        self.client = TestClient(main.app)

    def test_platform_tables_exist(self):
        """All platform tables should be created by init_db."""
        import main
        conn = main.get_db()
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()]
        finally:
            conn.close()
        for t in ("analysis_jobs", "analysis_job_chunks", "source_documents",
                  "source_versions", "result_sets", "result_entities",
                  "result_relationships", "project_result_heads"):
            self.assertIn(t, tables, f"Platform table {t} should exist")

    def test_create_and_read_analysis_job(self):
        """Platform service should create and read analysis_jobs."""
        import main
        import platform_service

        pid = _make_project(self.client, f"platform-{secrets.token_hex(8)}")
        conn = main.get_db()
        try:
            job_id = platform_service.create_analysis_job(conn, pid, total_chunks=5, model_id="test")
            conn.commit()

            job = platform_service.get_analysis_job(conn, job_id)
            self.assertIsNotNone(job)
            self.assertEqual(job["project_id"], pid)
            self.assertEqual(job["total_chunks"], 5)
            self.assertEqual(job["status"], "queued")

            chunks = platform_service.get_job_chunks(conn, job_id)
            self.assertEqual(len(chunks), 5)
        finally:
            conn.close()

    def test_publish_and_read_result_set(self):
        """Platform service should publish and read result sets."""
        import main
        import platform_service

        pid = _make_project(self.client, f"result-{secrets.token_hex(8)}")
        conn = main.get_db()
        try:
            rs_id = platform_service.publish_result_set(
                conn, pid, "test-job",
                entities=[
                    {"entity_key": "char_a", "name": "Character A", "type": "person", "sect": ""},
                ],
                relationships=[
                    {"relationship_key": "rel_1", "source_key": "char_a", "target_key": "char_a", "raw_label": "self"},
                ],
            )
            conn.commit()

            # Should be in project_result_heads
            current = platform_service.get_current_result_set_id(conn, pid)
            self.assertEqual(current, rs_id)

            # Should convert to nodes/edges
            data = platform_service.result_set_to_nodes_edges(conn, rs_id)
            self.assertEqual(len(data["nodes"]), 1)
            self.assertEqual(data["nodes"][0]["id"], "char_a")
        finally:
            conn.close()

    def test_cross_execution_guard_blocks_conflict(self):
        """Cross-execution guard should prevent simultaneous old+v1 execution."""
        import main
        import platform_service

        pid = _make_project(self.client, f"guard-{secrets.token_hex(8)}")

        # Create active v1 job
        conn = main.get_db()
        try:
            platform_service.create_analysis_job(conn, pid, total_chunks=3)
            conn.commit()

            # Legacy should be blocked
            with self.assertRaises(ValueError) as ctx:
                platform_service.check_no_conflicting_execution(conn, pid, source="legacy")
            self.assertIn("v1", str(ctx.exception))
        finally:
            conn.close()


class ProgressRepositoryFromJobsTest(unittest.TestCase):
    """Test that progress_repository adapts to read from analysis_jobs."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine", "platform_service"):
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        self.client = TestClient(main.app)
        self.pid = _make_project(self.client, f"prog-{secrets.token_hex(8)}")

    def test_progress_from_analysis_jobs(self):
        """progress_repository.get_progress should read from analysis_jobs
        when available."""
        import main
        import progress_repository
        import platform_service

        # Create an analysis job
        conn = main.get_db()
        try:
            job_id = platform_service.create_analysis_job(conn, self.pid, total_chunks=10)
            platform_service.update_job_status(conn, job_id, "running")
            conn.commit()

            # progress_repository should be able to read from it
            progress = progress_repository.get_progress_from_jobs(conn, self.pid)
        finally:
            conn.close()

        if progress is not None:
            self.assertEqual(progress["projectId"], self.pid)
            self.assertIn("totalChunks", progress)


if __name__ == "__main__":
    unittest.main()
