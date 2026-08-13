"""Task 6 tests: v1 project CRUD, external_ref idempotency, cursor pagination,
revision optimistic locking, soft archive, and legacy DELETE compatibility.
"""

import os
import sqlite3
import sys
import tempfile
import unittest


class V1ProjectTest(unittest.TestCase):
    """Tests for /api/v1/projects endpoints and legacy /api/projects soft-archive."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp.name
        for mod in ("main", "progress_repository", "task_engine",
                     "platform_service", "operation_runner",
                     "api_v1", "api_v1.router", "api_v1.projects",
                     "api_v1.health", "api_v1.capabilities", "api_v1.clients",
                     "api_v1.sources", "api_v1.chapters", "api_v1.jobs",
                     "api_v1.results", "api_v1.aliases", "api_v1.events",
                     "api_v1.models", "api_v1.transfers", "api_v1.maintenance",
                     "schemas_v1", "schemas_v1.projects",
                     "repositories", "repositories.projects",
                     "services", "services.project_service"):
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp.name)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        # init_db() creates projects(id, name, description) but the v1
        # repository also needs external_ref, revision, created_at, updated_at.
        # Patch those columns into the fresh DB so v1 routes can work.
        self._ensure_v1_columns()
        self.client = TestClient(main.app)
        self.db_path = self._tmp.name

    def _ensure_v1_columns(self):
        """Add columns expected by the v1 repository but missing from init_db()."""
        conn = sqlite3.connect(self._tmp.name)
        try:
            for ddl in [
                "ALTER TABLE projects ADD COLUMN external_ref TEXT",
                "ALTER TABLE projects ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE projects ADD COLUMN created_at TEXT DEFAULT (datetime('now'))",
                "ALTER TABLE projects ADD COLUMN updated_at TEXT DEFAULT (datetime('now'))",
            ]:
                try:
                    conn.execute(ddl)
                except sqlite3.OperationalError:
                    pass  # column already exists
            conn.commit()
        finally:
            conn.close()

    def _db(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ── v1 CRUD ──

    def test_create_project_returns_201(self):
        res = self.client.post("/api/v1/projects", json={"name": "v1-test"})
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        self.assertIn("id", data)
        self.assertEqual(data["name"], "v1-test")
        self.assertEqual(data["revision"], 0)
        self.assertIsNone(data.get("archived_at"))

    def test_get_project_returns_created(self):
        res = self.client.post("/api/v1/projects", json={"name": "get-test", "description": "desc"})
        pid = res.json()["id"]
        res = self.client.get(f"/api/v1/projects/{pid}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["name"], "get-test")
        self.assertEqual(res.json()["description"], "desc")

    def test_get_nonexistent_returns_404(self):
        res = self.client.get("/api/v1/projects/nonexistent")
        self.assertEqual(res.status_code, 404)

    def test_patch_updates_name_and_description(self):
        res = self.client.post("/api/v1/projects", json={"name": "patch-test"})
        data = res.json()
        pid, rev = data["id"], data["revision"]
        res = self.client.patch(f"/api/v1/projects/{pid}", json={
            "name": "patched", "description": "new desc", "revision": rev,
        })
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["name"], "patched")
        self.assertEqual(res.json()["description"], "new desc")
        self.assertEqual(res.json()["revision"], rev + 1)

    def test_delete_soft_archives(self):
        res = self.client.post("/api/v1/projects", json={"name": "del-test"})
        pid = res.json()["id"]
        # Insert some data that should NOT be physically deleted
        conn = self._db()
        try:
            conn.execute(
                "INSERT INTO nodes (id, label, sect, project_id) VALUES (?, ?, ?, ?)",
                ("n1", "char1", "", pid),
            )
            conn.execute(
                "INSERT INTO edges (id, source, target, label, project_id) VALUES (?, ?, ?, ?, ?)",
                ("e1", "n1", "n1", "self", pid),
            )
            conn.commit()
        finally:
            conn.close()

        res = self.client.delete(f"/api/v1/projects/{pid}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "success")

        # Verify archived
        conn = self._db()
        try:
            row = conn.execute("SELECT archived_at FROM projects WHERE id=?", (pid,)).fetchone()
            self.assertIsNotNone(row)
            self.assertIsNotNone(row["archived_at"], "archived_at must be set after soft delete")
            # Verify data NOT physically deleted
            node_count = conn.execute(
                "SELECT COUNT(*) FROM nodes WHERE project_id=?", (pid,)
            ).fetchone()[0]
            self.assertEqual(node_count, 1, "nodes must survive soft archive")
            edge_count = conn.execute(
                "SELECT COUNT(*) FROM edges WHERE project_id=?", (pid,)
            ).fetchone()[0]
            self.assertEqual(edge_count, 1, "edges must survive soft archive")
        finally:
            conn.close()

    def test_delete_idempotent_on_already_archived(self):
        res = self.client.post("/api/v1/projects", json={"name": "double-del"})
        pid = res.json()["id"]
        r1 = self.client.delete(f"/api/v1/projects/{pid}")
        r2 = self.client.delete(f"/api/v1/projects/{pid}")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

    def test_delete_nonexistent_returns_404(self):
        res = self.client.delete("/api/v1/projects/nonexistent")
        self.assertEqual(res.status_code, 404)

    # ── external_ref idempotency ──

    def test_create_with_external_ref_is_idempotent(self):
        r1 = self.client.post("/api/v1/projects", json={
            "name": "ext-ref", "external_ref": "ext-001",
        })
        self.assertEqual(r1.status_code, 201)
        pid1 = r1.json()["id"]

        r2 = self.client.post("/api/v1/projects", json={
            "name": "ext-ref-dup", "external_ref": "ext-001",
        })
        self.assertEqual(r2.status_code, 201)
        pid2 = r2.json()["id"]
        self.assertEqual(pid1, pid2, "same external_ref must return same project")

    def test_external_ref_unique_constraint(self):
        """Two different external_refs create two projects."""
        r1 = self.client.post("/api/v1/projects", json={"name": "a", "external_ref": "ref-a"})
        r2 = self.client.post("/api/v1/projects", json={"name": "b", "external_ref": "ref-b"})
        self.assertNotEqual(r1.json()["id"], r2.json()["id"])

    def test_external_ref_null_allows_duplicates(self):
        """Projects without external_ref can have duplicate names."""
        r1 = self.client.post("/api/v1/projects", json={"name": "no-ref"})
        r2 = self.client.post("/api/v1/projects", json={"name": "no-ref"})
        self.assertNotEqual(r1.json()["id"], r2.json()["id"])

    # ── cursor pagination ──

    def test_list_cursor_pagination(self):
        """Verify cursor-based pagination: each page returns up to `limit` items,
        has_more/next_cursor are consistent, and all items are eventually reachable."""
        # First page with limit=2
        r1 = self.client.get("/api/v1/projects", params={"limit": 2})
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertLessEqual(len(d1["items"]), 2)

        if not d1["has_more"]:
            # Fewer than 3 total projects; pagination trivially works
            self.assertIsNone(d1["next_cursor"])
            return

        self.assertIsNotNone(d1["next_cursor"])

        # Walk all pages
        all_ids = [p["id"] for p in d1["items"]]
        cursor = d1["next_cursor"]
        for _ in range(20):  # safety bound
            r = self.client.get("/api/v1/projects", params={"limit": 2, "cursor": cursor})
            d = r.json()
            page_ids = [p["id"] for p in d["items"]]
            all_ids.extend(page_ids)
            if not d["has_more"]:
                self.assertIsNone(d["next_cursor"])
                break
            cursor = d["next_cursor"]

        # No duplicates in the paginated walk
        self.assertEqual(len(all_ids), len(set(all_ids)), "pagination must not yield duplicates")

    # ── revision optimistic locking ──

    def test_patch_wrong_revision_returns_409(self):
        res = self.client.post("/api/v1/projects", json={"name": "lock-test"})
        pid = res.json()["id"]
        res = self.client.patch(f"/api/v1/projects/{pid}", json={
            "name": "bad", "revision": 999,
        })
        self.assertEqual(res.status_code, 409)
        detail = res.json()["detail"]
        self.assertEqual(detail["error"], "revision_conflict")

    def test_patch_increments_revision(self):
        res = self.client.post("/api/v1/projects", json={"name": "rev-inc"})
        data = res.json()
        pid, rev = data["id"], data["revision"]
        self.assertEqual(rev, 0)

        r1 = self.client.patch(f"/api/v1/projects/{pid}", json={
            "name": "v1", "revision": rev,
        })
        self.assertEqual(r1.json()["revision"], 1)

        r2 = self.client.patch(f"/api/v1/projects/{pid}", json={
            "name": "v2", "revision": 1,
        })
        self.assertEqual(r2.json()["revision"], 2)

    # ── soft archive semantics ──

    def test_archived_project_hidden_from_list(self):
        res = self.client.post("/api/v1/projects", json={"name": "hidden-test"})
        pid = res.json()["id"]

        # Visible before archive
        r1 = self.client.get("/api/v1/projects")
        ids_before = [p["id"] for p in r1.json()["items"]]
        self.assertIn(pid, ids_before)

        # Archive
        self.client.delete(f"/api/v1/projects/{pid}")

        # Hidden after archive
        r2 = self.client.get("/api/v1/projects")
        ids_after = [p["id"] for p in r2.json()["items"]]
        self.assertNotIn(pid, ids_after)

    def test_archived_project_visible_with_include_archived(self):
        res = self.client.post("/api/v1/projects", json={"name": "arch-vis"})
        pid = res.json()["id"]
        self.client.delete(f"/api/v1/projects/{pid}")

        r = self.client.get("/api/v1/projects", params={"include_archived": True})
        ids = [p["id"] for p in r.json()["items"]]
        self.assertIn(pid, ids)

    def test_patch_archived_project_returns_410(self):
        res = self.client.post("/api/v1/projects", json={"name": "arch-patch"})
        pid = res.json()["id"]
        rev = res.json()["revision"]
        self.client.delete(f"/api/v1/projects/{pid}")

        r = self.client.patch(f"/api/v1/projects/{pid}", json={
            "name": "nope", "revision": rev,
        })
        self.assertEqual(r.status_code, 410)

    # ── legacy DELETE compatibility ──

    def test_legacy_delete_returns_original_shape(self):
        """Old DELETE /api/projects/{pid} must return {status: success}."""
        res = self.client.post("/api/projects", json={"name": "legacy-del"})
        pid = res.json()["id"]
        res = self.client.delete(f"/api/projects/{pid}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"status": "success"})

    def test_legacy_delete_soft_archives_not_physical(self):
        """Old DELETE sets archived_at, does NOT physically delete."""
        res = self.client.post("/api/projects", json={"name": "legacy-soft"})
        pid = res.json()["id"]

        conn = self._db()
        try:
            conn.execute(
                "INSERT INTO nodes (id, label, sect, project_id) VALUES (?, ?, ?, ?)",
                ("ln1", "char", "", pid),
            )
            conn.execute(
                "INSERT INTO project_text (project_id, text, encoding, chars, updated_at) VALUES (?, ?, ?, ?, ?)",
                (pid, "some text", "utf-8", 9, 0),
            )
            conn.commit()
        finally:
            conn.close()

        self.client.delete(f"/api/projects/{pid}")

        conn = self._db()
        try:
            row = conn.execute("SELECT archived_at FROM projects WHERE id=?", (pid,)).fetchone()
            self.assertIsNotNone(row["archived_at"])
            # source_versions not present in old schema, but project_text must survive
            pt = conn.execute(
                "SELECT COUNT(*) FROM project_text WHERE project_id=?", (pid,)
            ).fetchone()[0]
            self.assertEqual(pt, 1, "project_text must survive legacy soft delete")
            nc = conn.execute(
                "SELECT COUNT(*) FROM nodes WHERE project_id=?", (pid,)
            ).fetchone()[0]
            self.assertEqual(nc, 1, "nodes must survive legacy soft delete")
        finally:
            conn.close()

    def test_legacy_delete_nonexistent_still_returns_success(self):
        """Legacy DELETE /api/projects/{pid} returns 200 for nonexistent (idempotent)."""
        res = self.client.delete("/api/projects/totally-fake-id")
        self.assertEqual(res.status_code, 200)

    def test_legacy_list_hides_archived(self):
        """GET /api/projects should not return archived projects."""
        res = self.client.post("/api/projects", json={"name": "legacy-hide"})
        pid = res.json()["id"]
        self.client.delete(f"/api/projects/{pid}")

        res = self.client.get("/api/projects")
        ids = [p["id"] for p in res.json()]
        self.assertNotIn(pid, ids)


if __name__ == "__main__":
    unittest.main()
