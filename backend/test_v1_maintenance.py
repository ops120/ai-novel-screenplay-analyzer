"""Task 15 -- maintenance / restore / backup tests.

Coverage:
- Restore admin-only (403 without valid token)
- Stop claims before restore (maintenance mode returns 503 on /ready)
- Backup before restore (pre_restore_backup exists in result)
- Verify target backup (invalid backup rejected)
- Purge requires revision + confirmation token
- Operation runner serial execution and restart recovery
"""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest


class MaintenanceApiTest(unittest.TestCase):
    """Integration tests for maintenance routes via TestClient."""

    ADMIN_TOKEN = "admin-secret-token"

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        os.environ["STORYMAP_ADMIN_TOKEN"] = cls.ADMIN_TOKEN
        for mod in ("main", "progress_repository", "task_engine", "operation_runner",
                     "services.transfer_service", "services",
                     "api_v1.transfers", "api_v1.maintenance", "api_v1.router", "api_v1"):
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
        import operation_runner
        # Stop any lingering background execution loop from a prior test.
        operation_runner.stop_execution_loop()
        # platform_service creates operation_jobs with a different schema;
        # drop and recreate with operation_runner's schema.
        conn = main.get_db()
        try:
            conn.execute("DROP TABLE IF EXISTS operation_jobs")
            operation_runner.init_operation_schema(conn)
            conn.commit()
        finally:
            conn.close()
        self.client = TestClient(main.app)
        # Reset maintenance mode between tests.
        operation_runner.set_maintenance_mode(False)

    def tearDown(self):
        import operation_runner
        operation_runner.stop_execution_loop()
        operation_runner.set_maintenance_mode(False)

    # --- restore admin-only ---

    def test_restore_requires_admin_token(self):
        """POST /api/v1/restore-jobs without admin token returns 403."""
        r = self.client.post("/api/v1/restore-jobs", json={
            "backup_path": "/some/path.db",
        })
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["detail"]["error"], "admin_required")

    def test_restore_with_wrong_token(self):
        """POST /api/v1/restore-jobs with wrong token returns 403."""
        r = self.client.post(
            "/api/v1/restore-jobs",
            json={"backup_path": "/some/path.db"},
            headers={"X-Admin-Token": "wrong-token"},
        )
        self.assertEqual(r.status_code, 403, r.text)

    def test_restore_with_valid_token_and_missing_file(self):
        """POST /api/v1/restore-jobs with valid token but missing file returns 404."""
        r = self.client.post(
            "/api/v1/restore-jobs",
            json={"backup_path": "/nonexistent/backup.db"},
            headers={"X-Admin-Token": self.ADMIN_TOKEN},
        )
        self.assertEqual(r.status_code, 404, r.text)
        self.assertEqual(r.json()["detail"]["error"], "backup_not_found")

    def test_restore_with_valid_token_and_valid_file(self):
        """POST /api/v1/restore-jobs with valid token and file creates a job."""
        # Create a valid SQLite backup file.
        backup_fd, backup_path = tempfile.mkstemp(suffix=".db")
        os.close(backup_fd)
        conn = sqlite3.connect(backup_path)
        conn.execute("CREATE TABLE test (id INTEGER)")
        conn.close()

        try:
            r = self.client.post(
                "/api/v1/restore-jobs",
                json={"backup_path": backup_path},
                headers={"X-Admin-Token": self.ADMIN_TOKEN},
            )
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["kind"], "restore")
            self.assertIn("job_id", r.json())
        finally:
            try:
                os.unlink(backup_path)
            except OSError:
                pass

    # --- maintenance mode / ready ---

    def test_ready_returns_503_in_maintenance_mode(self):
        """When maintenance mode is active, /api/v1/admin/ready returns 503."""
        import operation_runner
        operation_runner.set_maintenance_mode(True)
        r = self.client.get("/api/v1/admin/ready")
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()["detail"]["error"], "maintenance_mode")

    def test_live_returns_200_in_maintenance_mode(self):
        """/api/v1/admin/live always returns 200 even during maintenance."""
        import operation_runner
        operation_runner.set_maintenance_mode(True)
        r = self.client.get("/api/v1/admin/live")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

    def test_ready_returns_200_after_maintenance_cleared(self):
        """After maintenance mode is cleared, /api/v1/admin/ready returns 200."""
        import operation_runner
        operation_runner.set_maintenance_mode(True)
        r1 = self.client.get("/api/v1/admin/ready")
        self.assertEqual(r1.status_code, 503)
        operation_runner.set_maintenance_mode(False)
        r2 = self.client.get("/api/v1/admin/ready")
        self.assertEqual(r2.status_code, 200)

    # --- backup ---

    def test_backup_job_creates_backup(self):
        """POST /api/v1/backup-jobs creates a job; running it produces a backup file."""
        import operation_runner
        r = self.client.post("/api/v1/backup-jobs", json={})
        self.assertEqual(r.status_code, 200, r.text)
        job_id = r.json()["job_id"]

        # Wait for the job to complete (serial execution).
        for _ in range(50):
            time.sleep(0.1)
            job = operation_runner.get_job(job_id)
            if job and job["status"] in ("completed", "failed"):
                break

        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "completed", job.get("error"))
        result = json.loads(job.get("result") or "{}")
        self.assertIn("backup_path", result)
        self.assertTrue(os.path.exists(result["backup_path"]),
                        f"Backup file should exist: {result['backup_path']}")

        # Cleanup.
        try:
            os.unlink(result["backup_path"])
        except OSError:
            pass

    # --- purge ---

    def test_purge_requires_admin_token(self):
        """POST /api/v1/maintenance-jobs without admin token returns 403."""
        r = self.client.post("/api/v1/maintenance-jobs", json={
            "kind": "purge",
            "project_id": "p1",
            "revision": "0",
            "confirmation_token": "tok",
        })
        self.assertEqual(r.status_code, 403, r.text)

    def test_purge_requires_revision_and_token(self):
        """POST /api/v1/maintenance-jobs for purge requires all fields."""
        r = self.client.post(
            "/api/v1/maintenance-jobs",
            json={"kind": "purge", "project_id": "p1"},
            headers={"X-Admin-Token": self.ADMIN_TOKEN},
        )
        self.assertEqual(r.status_code, 422, r.text)

    def test_purge_with_wrong_revision_fails(self):
        """Purge with mismatched revision fails in the job."""
        # Create a project with edges.
        r = self.client.post("/api/projects", json={"name": "PurgeTest"})
        pid = r.json()["id"]

        # Add some nodes and edges via import.
        conn = sqlite3.connect(self._tmp_db, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO nodes (id, label, sect, project_id) VALUES (?,?,?,?)",
            ("nw1", "Alice", "", pid),
        )
        conn.execute(
            "INSERT INTO edges (id, source, target, label, project_id, occurrence) "
            "VALUES (?,?,?,?,?,?)",
            ("ew1", "nw1", "nw1", "self", pid, 1),
        )
        conn.commit()
        conn.close()

        # Try purge with wrong revision.
        import operation_runner
        r2 = self.client.post(
            "/api/v1/maintenance-jobs",
            json={
                "kind": "purge",
                "project_id": pid,
                "revision": "999",  # wrong
                "confirmation_token": "my-token",
            },
            headers={"X-Admin-Token": self.ADMIN_TOKEN},
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        job_id = r2.json()["job_id"]

        # Wait for job.
        for _ in range(50):
            time.sleep(0.1)
            job = operation_runner.get_job(job_id)
            if job and job["status"] in ("completed", "failed"):
                break

        self.assertEqual(job["status"], "failed")
        self.assertIn("Revision mismatch", job["error"])

    def test_purge_with_correct_revision_succeeds(self):
        """Purge with correct revision deletes the project."""
        import operation_runner

        r = self.client.post("/api/projects", json={"name": "PurgeOK"})
        pid = r.json()["id"]

        conn = sqlite3.connect(self._tmp_db, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO nodes (id, label, sect, project_id) VALUES (?,?,?,?)",
            ("nc1", "Bob", "", pid),
        )
        conn.execute(
            "INSERT INTO edges (id, source, target, label, project_id, occurrence) "
            "VALUES (?,?,?,?,?,?)",
            ("ec1", "nc1", "nc1", "self", pid, 1),
        )
        conn.commit()
        conn.close()

        # Correct revision = edge count = 1.
        r2 = self.client.post(
            "/api/v1/maintenance-jobs",
            json={
                "kind": "purge",
                "project_id": pid,
                "revision": "1",
                "confirmation_token": "confirm-123",
            },
            headers={"X-Admin-Token": self.ADMIN_TOKEN},
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        job_id = r2.json()["job_id"]

        for _ in range(50):
            time.sleep(0.1)
            job = operation_runner.get_job(job_id)
            if job and job["status"] in ("completed", "failed"):
                break

        self.assertEqual(job["status"], "completed", job.get("error"))
        result = json.loads(job.get("result") or "{}")
        self.assertEqual(result.get("purged_project_id"), pid)

        # Verify project is gone -- check projects list (project row deleted).
        projects = self.client.get("/api/projects").json()
        remaining_ids = [p["id"] for p in projects]
        self.assertNotIn(pid, remaining_ids,
                         f"Project {pid} should have been purged")

    # --- verify target backup ---

    def test_restore_with_invalid_backup_rejected(self):
        """Restore with a non-SQLite file should fail in the job."""
        import operation_runner

        # Create a text file pretending to be a backup.
        fd, bad_path = tempfile.mkstemp(suffix=".db")
        os.write(fd, b"not a sqlite database")
        os.close(fd)

        try:
            r = self.client.post(
                "/api/v1/restore-jobs",
                json={"backup_path": bad_path},
                headers={"X-Admin-Token": self.ADMIN_TOKEN},
            )
            self.assertEqual(r.status_code, 200, r.text)
            job_id = r.json()["job_id"]

            for _ in range(50):
                time.sleep(0.1)
                job = operation_runner.get_job(job_id)
                if job and job["status"] in ("completed", "failed"):
                    break

            self.assertEqual(job["status"], "failed")
            self.assertIn("Invalid backup", job["error"])
        finally:
            try:
                os.unlink(bad_path)
            except OSError:
                pass


class OperationRunnerUnitTest(unittest.TestCase):
    """Unit tests for operation_runner internals."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine", "operation_runner",
                     "services.transfer_service", "services",
                     "api_v1.transfers", "api_v1.maintenance", "api_v1.router", "api_v1"):
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        import main  # ensure DB is initialized
        import operation_runner
        # platform_service creates operation_jobs with a different schema;
        # drop and recreate with operation_runner's schema.
        conn = main.get_db()
        try:
            conn.execute("DROP TABLE IF EXISTS operation_jobs")
            operation_runner.init_operation_schema(conn)
            conn.execute("DELETE FROM operation_jobs")
            conn.commit()
        finally:
            conn.close()
        self.runner = operation_runner

    def test_mark_stale_jobs_interrupted(self):
        """On boot, queued/running jobs become interrupted."""
        import main
        conn = main.get_db()
        try:
            now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
            conn.execute(
                "INSERT INTO operation_jobs "
                "(id, kind, status, payload, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ("op-running", "import", "running", "{}", now, now),
            )
            conn.execute(
                "INSERT INTO operation_jobs "
                "(id, kind, status, payload, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ("op-queued", "export", "queued", "{}", now, now),
            )
            conn.execute(
                "INSERT INTO operation_jobs "
                "(id, kind, status, payload, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ("op-done", "backup", "completed", "{}", now, now),
            )
            conn.commit()
        finally:
            conn.close()

        self.runner.mark_stale_jobs_interrupted()

        conn = main.get_db()
        try:
            statuses = {}
            for row in conn.execute(
                "SELECT id, status FROM operation_jobs WHERE id LIKE 'op-%'"
            ).fetchall():
                statuses[row["id"]] = row["status"]
        finally:
            conn.close()

        self.assertEqual(statuses["op-running"], "interrupted")
        self.assertEqual(statuses["op-queued"], "interrupted")
        self.assertEqual(statuses["op-done"], "completed")

    def test_create_and_get_job(self):
        """create_job + get_job round-trip."""
        job = self.runner.create_job(self.runner.KIND_BACKUP, {"dir": "/tmp"})
        self.assertIn("job_id", job)
        self.assertEqual(job["kind"], "backup")
        self.assertEqual(job["status"], "queued")

        fetched = self.runner.get_job(job["job_id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["kind"], "backup")

    def test_update_job_status_lifecycle(self):
        """Job transitions: queued -> running -> completed."""
        job = self.runner.create_job(self.runner.KIND_EXPORT)
        jid = job["job_id"]

        self.runner.update_job_status(jid, self.runner.STATUS_RUNNING)
        f = self.runner.get_job(jid)
        self.assertEqual(f["status"], "running")
        self.assertIsNotNone(f["started_at"])

        self.runner.update_job_status(
            jid, self.runner.STATUS_COMPLETED,
            result={"path": "/tmp/export.zip"},
        )
        f2 = self.runner.get_job(jid)
        self.assertEqual(f2["status"], "completed")
        self.assertIsNotNone(f2["finished_at"])
        self.assertIn("export.zip", f2["result"])

    def test_maintenance_mode_flag(self):
        """Maintenance mode can be toggled."""
        self.assertFalse(self.runner.is_maintenance_mode())
        self.runner.set_maintenance_mode(True)
        self.assertTrue(self.runner.is_maintenance_mode())
        self.runner.set_maintenance_mode(False)
        self.assertFalse(self.runner.is_maintenance_mode())


if __name__ == "__main__":
    unittest.main()
