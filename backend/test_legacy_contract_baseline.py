"""Legacy contract baseline tests.

Verifies that the existing /api/* routes are unchanged after Task 4
(platform protocol addition).  Run alongside test_v1_contract.py to
confirm the v1 mount does not break the legacy surface.
"""

import os
import sys
import tempfile
import unittest


class LegacyContractBaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine",
                     "api_v1", "api_v1.router", "api_v1.health",
                     "api_v1.capabilities", "api_v1.dependencies",
                     "api_v1.errors", "schemas_v1", "schemas_v1.common"):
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

    # ---- /api/projects ----

    def test_list_projects_returns_list(self):
        res = self.client.get("/api/projects")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    def test_create_project(self):
        name = f"baseline-{id(self)}"
        res = self.client.post("/api/projects", json={"name": name})
        self.assertEqual(res.status_code, 200)
        self.assertIn("id", res.json())
        # Cleanup
        self.client.delete(f"/api/projects/{res.json()['id']}")

    def test_delete_nonexistent_project_returns_success(self):
        res = self.client.delete("/api/projects/nonexistent-id-xyz")
        # DELETE is idempotent; no rows affected is still 200
        self.assertEqual(res.status_code, 200)

    # ---- /api/llm-models ----

    def test_list_llm_models_returns_list(self):
        res = self.client.get("/api/llm-models")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    def test_get_default_model(self):
        res = self.client.get("/api/llm-models/default")
        self.assertEqual(res.status_code, 200)

    # ---- /api/task-progress ----

    def test_list_task_progress(self):
        res = self.client.get("/api/task-progress")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    # ---- 422 for missing model on analyze ----

    def test_analyze_without_registered_model_returns_422(self):
        res = self.client.post(
            "/api/projects/fake-id/analyze",
            json={"text": "hello", "model_id": "nonexistent-model"},
        )
        # model_not_registered → 422 or 404 (project not found first)
        self.assertIn(res.status_code, (404, 422))


if __name__ == "__main__":
    unittest.main()
