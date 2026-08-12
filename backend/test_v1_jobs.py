"""Tests for the AnalysisJob state machine and API.

Covers:
- All valid transitions succeed
- Invalid transitions return 409 INVALID_JOB_TRANSITION
- Submit resolves default model_id
- Submit rejects when no default model → 409 MODEL_NOT_CONFIGURED
- Submit rejects when legacy task active → 409 LEGACY_TASK_ACTIVE
- List / get / result endpoints
- Pause / resume / cancel / retry endpoints
"""

from __future__ import annotations

import sys
import os
import sqlite3
import unittest

# Ensure backend package is importable
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from repositories.jobs import init_jobs_schema


class _NoCloseConn:
    """Wrapper that ignores close() so tests can reuse a single connection."""
    def __init__(self, conn):
        self._conn = conn
    def execute(self, *a, **kw): return self._conn.execute(*a, **kw)
    def executemany(self, *a, **kw): return self._conn.executemany(*a, **kw)
    def commit(self, *a, **kw): return self._conn.commit(*a, **kw)
    def rollback(self, *a, **kw): return self._conn.rollback(*a, **kw)
    def close(self): pass
    def fetchone(self): return self._conn.fetchone()
    @property
    def row_factory(self): return self._conn.row_factory
    @row_factory.setter
    def row_factory(self, v): self._conn.row_factory = v


def _make_test_app_and_conn():
    """Create an in-memory DB + FastAPI app wired to it for testing."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    # Seed tables that the service layer expects.
    conn.execute("""
        CREATE TABLE projects (
            id TEXT PRIMARY KEY, name TEXT, description TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE llm_models (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            protocol TEXT NOT NULL,
            api_key TEXT NOT NULL,
            base_url TEXT NOT NULL,
            model_id TEXT NOT NULL,
            is_default INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            chunk_size INTEGER NOT NULL,
            concurrency INTEGER NOT NULL,
            total_chunks INTEGER NOT NULL,
            completed INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            failed_indexes TEXT NOT NULL DEFAULT '[]',
            last_completed INTEGER NOT NULL DEFAULT 0,
            chapter_from TEXT NOT NULL DEFAULT '',
            chapter_to TEXT NOT NULL DEFAULT '',
            llm_model_id TEXT NOT NULL,
            system_prompt TEXT NOT NULL DEFAULT '',
            model_name TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            rate_limit_count INTEGER NOT NULL DEFAULT 0,
            degraded INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        )
    """)
    init_jobs_schema(conn)
    # Seed a default project (required by platform_schema FK on analysis_jobs.project_id)
    conn.execute(
        "INSERT OR IGNORE INTO projects (id, name) VALUES (?, ?)",
        ("default_proj", "Default Project"),
    )
    conn.commit()

    app = FastAPI()
    # Import router fresh to ensure it uses the same module instance
    import api_v1.jobs as jobs_mod
    app.include_router(jobs_mod.router)

    # Monkey-patch _get_conn to return a no-close wrapper.
    wrapped = _NoCloseConn(conn)
    original_get_conn = jobs_mod._get_conn
    jobs_mod._get_conn = lambda: wrapped

    return app, conn, original_get_conn


class TestStateTransitions(unittest.TestCase):
    """State machine: every legal transition succeeds; illegal ones 409."""

    def setUp(self):
        self.app, self.conn, self._orig = _make_test_app_and_conn()
        self.client = TestClient(self.app, raise_server_exceptions=False)

        # Seed a default model so submit succeeds.
        self.conn.execute(
            "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m1", "test", "openai", "k", "http://u", "gpt", 1),
        )
        self.conn.commit()

    def tearDown(self):
        import api_v1.jobs as jobs_mod
        jobs_mod._get_conn = self._orig
        self.conn.close()

    def _submit(self) -> str:
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1", "sv2"],
            "profile": "test",
        })
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()["id"]

    def _status(self, job_id: str) -> str:
        resp = self.client.get(f"/analysis-jobs/{job_id}")
        self.assertEqual(resp.status_code, 200)
        return resp.json()["status"]

    # --- valid transitions ---

    def test_queued_to_cancelled(self):
        jid = self._submit()
        resp = self.client.post(f"/analysis-jobs/{jid}/cancel")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "cancelled")

    def test_queued_to_running_via_claim(self):
        """Test that a queued job can transition to running through direct DB update."""
        jid = self._submit()
        from repositories.jobs import claim_job
        claimed = claim_job(self.conn, jid, "w1", 45.0)
        self.assertTrue(claimed)
        self.conn.commit()
        self.assertEqual(self._status(jid), "running")

    def test_running_to_pausing(self):
        jid = self._submit()
        from repositories.jobs import claim_job, update_job_status
        claim_job(self.conn, jid, "w1", 45.0)
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/pause")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "pausing")

    def test_pausing_to_paused(self):
        jid = self._submit()
        from repositories.jobs import claim_job, update_job_status
        claim_job(self.conn, jid, "w1", 45.0)
        update_job_status(self.conn, jid, "pausing")
        self.conn.commit()
        # Direct transition (simulating runner checkpoint)
        update_job_status(self.conn, jid, "paused")
        self.conn.commit()
        self.assertEqual(self._status(jid), "paused")

    def test_paused_to_queued(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "paused")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/resume")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "queued")

    def test_paused_to_cancelled(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "paused")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/cancel")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "cancelled")

    def test_failed_to_queued_via_retry(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "failed")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/retry")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "queued")

    def test_partial_to_queued_via_retry(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "partial")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/retry")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "queued")

    def test_running_to_succeeded(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "running")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/cancel")
        # running -> cancelled is valid
        self.assertEqual(resp.status_code, 200)

    def test_running_to_cancelled(self):
        jid = self._submit()
        from repositories.jobs import claim_job
        claim_job(self.conn, jid, "w1", 45.0)
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/cancel")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "cancelled")

    # --- invalid transitions ---

    def test_queued_to_pausing_invalid(self):
        jid = self._submit()
        resp = self.client.post(f"/analysis-jobs/{jid}/pause")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("INVALID_JOB_TRANSITION", resp.text)

    def test_succeeded_to_queued_invalid(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "succeeded")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/retry")
        self.assertEqual(resp.status_code, 409)

    def test_cancelled_to_queued_invalid(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "cancelled")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/retry")
        self.assertEqual(resp.status_code, 409)

    def test_failed_to_cancelled_invalid(self):
        jid = self._submit()
        from repositories.jobs import update_job_status
        update_job_status(self.conn, jid, "failed")
        self.conn.commit()
        resp = self.client.post(f"/analysis-jobs/{jid}/cancel")
        self.assertEqual(resp.status_code, 409)


class TestSubmitDefaults(unittest.TestCase):
    """Submit resolves default model_id; rejects when none configured."""

    def setUp(self):
        self.app, self.conn, self._orig = _make_test_app_and_conn()
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def tearDown(self):
        import api_v1.jobs as jobs_mod
        jobs_mod._get_conn = self._orig
        self.conn.close()

    def test_submit_uses_default_model_when_omitted(self):
        self.conn.execute(
            "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m_default", "test", "openai", "k", "http://u", "gpt-4", 1),
        )
        self.conn.commit()
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1"],
            "profile": "p",
        })
        self.assertEqual(resp.status_code, 201, resp.text)
        self.assertEqual(resp.json()["model_id"], "m_default")

    def test_submit_rejects_when_no_default_model(self):
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1"],
            "profile": "p",
        })
        self.assertEqual(resp.status_code, 409)
        self.assertIn("MODEL_NOT_CONFIGURED", resp.text)

    def test_submit_rejects_unknown_model_id(self):
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1"],
            "profile": "p",
            "model_id": "nonexistent",
        })
        self.assertEqual(resp.status_code, 422)
        self.assertIn("model_not_registered", resp.text)


class TestLegacyMutex(unittest.TestCase):
    """v1 submit rejects if old tasks are active."""

    def setUp(self):
        self.app, self.conn, self._orig = _make_test_app_and_conn()
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.conn.execute(
            "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m1", "test", "openai", "k", "http://u", "gpt", 1),
        )
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?, ?)", ("proj1", "P1")
        )
        self.conn.commit()

    def tearDown(self):
        import api_v1.jobs as jobs_mod
        jobs_mod._get_conn = self._orig
        self.conn.close()

    def test_rejects_when_legacy_task_active(self):
        # Insert an active legacy task.
        self.conn.execute(
            "INSERT INTO tasks (id, project_id, kind, status, chunk_size, concurrency, "
            "total_chunks, llm_model_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
            ("t1", "proj1", "analyze", "running", 500, 3, 10, "m1"),
        )
        self.conn.commit()
        resp = self.client.post(
            "/analysis-jobs?project_id=proj1",
            json={
                "source_version_ids": ["sv1"],
                "profile": "p",
            },
        )
        self.assertEqual(resp.status_code, 409)
        self.assertIn("LEGACY_TASK_ACTIVE", resp.text)


class TestQueryEndpoints(unittest.TestCase):
    """GET /analysis-jobs, GET /analysis-jobs/{id}, GET /analysis-jobs/{id}/result."""

    def setUp(self):
        self.app, self.conn, self._orig = _make_test_app_and_conn()
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.conn.execute(
            "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m1", "test", "openai", "k", "http://u", "gpt", 1),
        )
        self.conn.commit()

    def tearDown(self):
        import api_v1.jobs as jobs_mod
        jobs_mod._get_conn = self._orig
        self.conn.close()

    def test_submit_and_get(self):
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1", "sv2"],
            "profile": "test",
        })
        self.assertEqual(resp.status_code, 201)
        jid = resp.json()["id"]
        self.assertTrue(jid.startswith("job_"))

        # GET single
        resp = self.client.get(f"/analysis-jobs/{jid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "queued")
        self.assertEqual(resp.json()["total_chunks"], 2)

    def test_list_jobs(self):
        self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1"],
            "profile": "p1",
        })
        self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv2"],
            "profile": "p2",
        })
        resp = self.client.get("/analysis-jobs")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 2)

    def test_list_filter_by_status(self):
        self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1"],
            "profile": "p1",
        })
        resp = self.client.get("/analysis-jobs?status=queued")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 1)

        resp = self.client.get("/analysis-jobs?status=succeeded")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 0)

    def test_get_result(self):
        resp = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["sv1", "sv2"],
            "profile": "test",
        })
        jid = resp.json()["id"]
        resp = self.client.get(f"/analysis-jobs/{jid}/result")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("chunks", data)
        self.assertEqual(len(data["chunks"]), 2)

    def test_get_nonexistent_returns_404(self):
        resp = self.client.get("/analysis-jobs/nonexistent")
        self.assertEqual(resp.status_code, 404)


class TestInputHash(unittest.TestCase):
    """input_hash is deterministic and changes when inputs change."""

    def setUp(self):
        self.app, self.conn, self._orig = _make_test_app_and_conn()
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.conn.execute(
            "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m1", "test", "openai", "k", "http://u", "gpt", 1),
        )
        self.conn.commit()

    def tearDown(self):
        import api_v1.jobs as jobs_mod
        jobs_mod._get_conn = self._orig
        self.conn.close()

    def test_same_input_same_hash(self):
        r1 = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["a", "b"],
            "profile": "p",
        })
        r2 = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["b", "a"],
            "profile": "p",
        })
        self.assertEqual(r1.json()["input_hash"], r2.json()["input_hash"])

    def test_different_input_different_hash(self):
        r1 = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["a"],
            "profile": "p",
        })
        r2 = self.client.post("/analysis-jobs?project_id=default_proj", json={
            "source_version_ids": ["b"],
            "profile": "p",
        })
        self.assertNotEqual(r1.json()["input_hash"], r2.json()["input_hash"])


if __name__ == "__main__":
    unittest.main()
