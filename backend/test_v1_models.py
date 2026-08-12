"""Tests for v1 model management API.

Covers:
  - POST /v1/models creates model, response has has_secret=true, never api_key
  - GET /v1/models lists models
  - GET /v1/models/{id} returns single model
  - PATCH /v1/models/{id} updates fields; missing api_key preserves existing key
  - DELETE /v1/models/{id} soft-deletes (archived_at set, 410 on re-fetch)
  - POST /v1/models/{id}:test with unreachable base_url returns 502
  - Old /api/llm-models endpoints still work after migration
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Generate a valid test master key
_TEST_MASTER_KEY_B64 = base64.b64encode(os.urandom(32)).decode("ascii")


def _setup_test_env():
    """Set master key env var and clear cached modules."""
    os.environ["STORYMAP_MASTER_KEY_B64"] = _TEST_MASTER_KEY_B64
    for mod_name in list(sys.modules):
        if mod_name in ("main", "services", "services.model_service",
                        "api_v1", "api_v1.models", "api_v1.router"):
            del sys.modules[mod_name]


def _import_main_with_db(db_path: str):
    """Import main with a temp DB, run init_db and v003 migration."""
    _setup_test_env()
    # Use the same pattern as test_project_description.py
    from test_project_description import _import_main_with_db as _imp
    main = _imp(db_path)
    main.init_db()
    # Run v003 migration
    from services.model_service import run_v003_migration
    run_v003_migration(db_path)
    # Register v1 router (main.py try/except may have failed during re-import)
    try:
        from api_v1.router import router as v1_router
        main.app.include_router(v1_router)
    except Exception:
        pass
    return main


def _bootstrap_app(main):
    """Create TestClient."""
    from fastapi.testclient import TestClient
    # Ensure v1 router is registered (may already be from _import_main_with_db)
    from api_v1.router import router as v1_router
    # Check if already registered to avoid duplicate routes
    already = any(r.path.startswith("/api/v1/models") for r in main.app.routes)
    if not already:
        main.app.include_router(v1_router)
    return TestClient(main.app)


class V1ModelsApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(prefix="storymap_v1models_", suffix=".db", delete=False)
        self.tmp.close()
        self.db_path = self.tmp.name
        self.main = _import_main_with_db(self.db_path)
        self.client = _bootstrap_app(self.main)

    def tearDown(self):
        try:
            self.client.close()
        except Exception:
            pass
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except (FileNotFoundError, PermissionError):
                pass

    def _create_model(self, **overrides):
        body = {
            "name": "GPT-4",
            "protocol": "openai",
            "api_key": "sk-test-key-12345",
            "base_url": "https://api.openai.com/v1",
            "model_id": "gpt-4",
            "is_default": False,
        }
        body.update(overrides)
        return self.client.post("/api/v1/models", json=body)

    # --- POST /v1/models ---

    def test_create_model_returns_success(self):
        r = self._create_model()
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertEqual(body["status"], "success")
        self.assertIn("id", body)

    def test_create_model_response_has_no_api_key(self):
        r = self._create_model()
        model_id = r.json()["id"]
        # GET the created model
        g = self.client.get(f"/api/v1/models/{model_id}")
        self.assertEqual(g.status_code, 200)
        self.assertNotIn("api_key", g.json())
        self.assertNotIn("api_key_ciphertext", g.json())
        self.assertTrue(g.json().get("has_secret"))

    def test_create_model_without_api_key_returns_422(self):
        body = {
            "name": "NoKey",
            "protocol": "openai",
            "api_key": "",
            "base_url": "https://example.com/v1",
            "model_id": "m1",
        }
        r = self.client.post("/api/v1/models", json=body)
        self.assertIn(r.status_code, (400, 422))

    # --- GET /v1/models ---

    def test_list_models_empty(self):
        r = self.client.get("/api/v1/models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [])

    def test_list_models_after_create(self):
        self._create_model(name="A")
        self._create_model(name="B")
        r = self.client.get("/api/v1/models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 2)

    def test_list_models_excludes_archived(self):
        r1 = self._create_model(name="Keep")
        keep_id = r1.json()["id"]
        r2 = self._create_model(name="Archive")
        archive_id = r2.json()["id"]
        self.client.delete(f"/api/v1/models/{archive_id}")
        r = self.client.get("/api/v1/models")
        ids = [m["id"] for m in r.json()]
        self.assertIn(keep_id, ids)
        self.assertNotIn(archive_id, ids)

    # --- PATCH /v1/models/{id} ---

    def test_update_model_name(self):
        r = self._create_model(name="Old")
        mid = r.json()["id"]
        u = self.client.patch(f"/api/v1/models/{mid}", json={"name": "New"})
        self.assertEqual(u.status_code, 200, u.text)
        g = self.client.get(f"/api/v1/models/{mid}")
        self.assertEqual(g.json()["name"], "New")

    def test_update_without_api_key_preserves_existing(self):
        r = self._create_model(api_key="sk-original")
        mid = r.json()["id"]
        # Update only name, no api_key
        u = self.client.patch(f"/api/v1/models/{mid}", json={"name": "Updated"})
        self.assertEqual(u.status_code, 200)
        # Verify the key is still usable (decrypt check)
        # We can't see the key in response, but we can verify has_secret is still true
        g = self.client.get(f"/api/v1/models/{mid}")
        self.assertTrue(g.json()["has_secret"])

    def test_update_with_new_api_key(self):
        r = self._create_model(api_key="sk-old")
        mid = r.json()["id"]
        u = self.client.patch(f"/api/v1/models/{mid}", json={"api_key": "sk-new"})
        self.assertEqual(u.status_code, 200)
        g = self.client.get(f"/api/v1/models/{mid}")
        self.assertTrue(g.json()["has_secret"])

    def test_update_archived_model_returns_410(self):
        r = self._create_model()
        mid = r.json()["id"]
        self.client.delete(f"/api/v1/models/{mid}")
        u = self.client.patch(f"/api/v1/models/{mid}", json={"name": "Nope"})
        self.assertEqual(u.status_code, 410)

    def test_update_nonexistent_returns_404(self):
        u = self.client.patch("/api/v1/models/llm_nonexist", json={"name": "X"})
        self.assertEqual(u.status_code, 404)

    # --- DELETE /v1/models/{id} ---

    def test_delete_soft_deletes(self):
        r = self._create_model()
        mid = r.json()["id"]
        d = self.client.delete(f"/api/v1/models/{mid}")
        self.assertEqual(d.status_code, 200)
        self.assertTrue(d.json().get("archived"))

    def test_deleted_model_returns_404_on_get(self):
        r = self._create_model()
        mid = r.json()["id"]
        self.client.delete(f"/api/v1/models/{mid}")
        g = self.client.get(f"/api/v1/models/{mid}")
        self.assertEqual(g.status_code, 404)

    def test_delete_nonexistent_returns_404(self):
        d = self.client.delete("/api/v1/models/llm_nonexist")
        self.assertEqual(d.status_code, 404)

    # --- POST /v1/models/{id}:test ---

    def test_test_unreachable_returns_502(self):
        r = self._create_model(
            api_key="sk-fake",
            base_url="http://127.0.0.1:1",
            model_id="any-model",
        )
        mid = r.json()["id"]
        t = self.client.post(f"/api/v1/models/{mid}:test")
        self.assertEqual(t.status_code, 502)
        self.assertEqual(t.json()["detail"]["error"], "upstream_error")

    def test_test_nonexistent_returns_422(self):
        t = self.client.post("/api/v1/models/llm_nonexist:test")
        self.assertEqual(t.status_code, 422)

    # --- DB-level: no plaintext after migration ---

    def test_no_plaintext_in_db_after_create(self):
        self._create_model(api_key="sk-should-not-appear")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        for row in conn.execute("SELECT * FROM llm_models").fetchall():
            for val in row:
                if isinstance(val, str):
                    self.assertNotIn("sk-should-not-appear", val)
        conn.close()

    # --- Old API compatibility ---

    def test_old_list_models_still_works(self):
        self._create_model(name="OldAPI")
        r = self.client.get("/api/llm-models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1)
        self.assertNotIn("api_key", r.json()[0])

    def test_old_get_default_still_works(self):
        self._create_model(name="Default", is_default=True)
        r = self.client.get("/api/llm-models/default")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.json())
        self.assertNotIn("api_key", r.json())


if __name__ == "__main__":
    unittest.main()
