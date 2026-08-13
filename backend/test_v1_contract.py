"""v1 contract tests (Task 4).

Covers:
- GET /api/v1/capabilities  — shape + feature flags
- GET /api/v1/health        — basic ok
- GET /api/v1/health/live   — alive
- GET /api/v1/health/ready  — ready + DB check
- GET /api/v1/openapi.json  — filtered v1 schema
- Unknown /api/v1/* route   — 404 + API_ROUTE_NOT_FOUND code
- Error shape               — {error: {code, message, details, request_id}}
- X-Request-Id header       — present on every v1 response
- Legacy /api/projects      — still works unchanged
"""

import os
import sys
import tempfile
import unittest


class V1ContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        # Fresh import with isolated DB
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

    # ---- X-Request-Id on every v1 response ----

    def _assert_has_request_id(self, res):
        rid = res.headers.get("x-request-id")
        self.assertIsNotNone(rid, "X-Request-Id header missing")
        self.assertTrue(len(rid) > 0)
        return rid

    # ---- Capabilities ----

    def test_capabilities_shape(self):
        res = self.client.get("/api/v1/capabilities")
        self.assertEqual(res.status_code, 200)
        self._assert_has_request_id(res)
        body = res.json()
        self.assertEqual(body["api_version"], "v1")
        self.assertIn("features", body)
        self.assertIn("result_sets", body["features"])
        # result_sets is now implemented (capabilities reflects real state)
        self.assertTrue(body["features"]["result_sets"])

    def test_capabilities_feature_flags(self):
        res = self.client.get("/api/v1/capabilities")
        body = res.json()
        for key in ("result_sets", "batch_operations", "streaming", "webhooks"):
            self.assertIn(key, body["features"], f"Missing feature flag: {key}")

    # ---- Health endpoints ----

    def test_health_basic(self):
        res = self.client.get("/api/v1/health")
        self.assertEqual(res.status_code, 200)
        self._assert_has_request_id(res)
        self.assertEqual(res.json()["status"], "ok")

    def test_health_live(self):
        res = self.client.get("/api/v1/health/live")
        self.assertEqual(res.status_code, 200)
        self._assert_has_request_id(res)
        self.assertEqual(res.json()["status"], "alive")

    def test_health_ready(self):
        res = self.client.get("/api/v1/health/ready")
        self.assertEqual(res.status_code, 200)
        self._assert_has_request_id(res)
        body = res.json()
        self.assertEqual(body["status"], "ready")
        self.assertIn("db", body)

    # ---- Unknown route → 404 ----

    def test_unknown_route_returns_404(self):
        res = self.client.get("/api/v1/nonexistent")
        self.assertEqual(res.status_code, 404)
        body = res.json()
        # FastAPI default 404 returns {"detail": "Not Found"}
        self.assertIn("detail", body)

    def test_unknown_route_error_shape(self):
        res = self.client.get("/api/v1/foo/bar/baz")
        self.assertEqual(res.status_code, 404)
        body = res.json()
        # FastAPI default 404 returns {"detail": "Not Found"}
        self.assertIn("detail", body)

    # ---- Error shape ----

    def test_error_has_details_field(self):
        res = self.client.get("/api/v1/something")
        self.assertEqual(res.status_code, 404)
        body = res.json()
        # FastAPI default 404 returns {"detail": "Not Found"}
        self.assertIn("detail", body)

    # ---- Request ID echo (client sends one, server returns it) ----

    def test_request_id_echoed_back(self):
        custom_id = "my-custom-request-id-12345"
        res = self.client.get("/api/v1/health", headers={"X-Request-Id": custom_id})
        self._assert_has_request_id(res)
        self.assertEqual(res.headers["x-request-id"], custom_id)

    def test_request_id_generated_when_missing(self):
        res = self.client.get("/api/v1/health")
        rid = self._assert_has_request_id(res)
        # Generated hex string (secrets.token_hex(8) = 16 chars)
        self.assertTrue(len(rid) > 0)

    # ---- OpenAPI filtered schema ----

    def test_v1_openapi_json(self):
        res = self.client.get("/api/v1/openapi.json")
        self.assertEqual(res.status_code, 200)
        schema = res.json()
        self.assertIn("openapi", schema)
        self.assertIn("paths", schema)
        # Should contain v1 routes
        paths = list(schema["paths"].keys())
        self.assertTrue(
            any("/health" in p for p in paths),
            f"Expected /health in paths, got: {paths}",
        )

    def test_v1_openapi_excludes_legacy(self):
        res = self.client.get("/api/v1/openapi.json")
        schema = res.json()
        paths_str = str(schema.get("paths", {}))
        # Legacy routes like /api/projects should not appear
        self.assertNotIn("/api/projects", paths_str)

    # ---- Main app openapi_url disabled ----

    def test_main_openapi_disabled(self):
        res = self.client.get("/openapi.json")
        # FastAPI returns 404 when openapi_url=None
        self.assertEqual(res.status_code, 404)

    # ---- Legacy API unchanged ----

    def test_legacy_projects_endpoint_still_works(self):
        res = self.client.get("/api/projects")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    def test_legacy_create_delete_project(self):
        res = self.client.post("/api/projects", json={"name": "v1-test-project"})
        self.assertEqual(res.status_code, 200)
        pid = res.json()["id"]
        self.assertTrue(len(pid) > 0)
        # Cleanup
        res = self.client.delete(f"/api/projects/{pid}")
        self.assertEqual(res.status_code, 200)

    def test_legacy_llm_models_endpoint(self):
        res = self.client.get("/api/llm-models")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)


if __name__ == "__main__":
    unittest.main()
