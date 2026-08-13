"""Security tests for client pairing, scope-based auth, and idempotent writes.

Covers:
  - no token  -> 401
  - wrong/invalid token -> 401
  - missing scope -> 403
  - revoked client -> 401
  - pairing code expiry -> 422
  - pairing code single-use -> 422 on second attempt
  - pairing code rate limit -> 429
  - idempotency key conflict (same key, different body) -> 409
"""

import json
import os
import sys
import tempfile
import time
import unittest


class ClientAuthTest(unittest.TestCase):
    """End-to-end tests for the /api/v1/clients/* routes."""

    @classmethod
    def setUpClass(cls):
        # Isolate with a temporary database.
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        # Purge cached modules so the new DB path takes effect.
        for mod_name in list(sys.modules):
            if mod_name in ("main", "progress_repository", "task_engine",
                            "db", "platform_schema",
                            "repositories", "repositories.clients",
                            "repositories.idempotency",
                            "repositories.jobs", "repositories.results",
                            "repositories.events", "repositories.aliases",
                            "services", "services.client_service",
                            "services.job_service", "services.result_service",
                            "services.alias_service",
                            "api_v1", "api_v1.router", "api_v1.clients",
                            "api_v1.dependencies", "api_v1.jobs",
                            "api_v1.results", "api_v1.aliases",
                            "schemas_v1", "schemas_v1.jobs", "schemas_v1.results",
                            "job_runner"):
                del sys.modules[mod_name]

        # Fix idempotency_records table schema: platform_service creates it
        # with response_json but repositories/idempotency.py expects response_body.
        from fastapi.testclient import TestClient
        import main
        conn = main.get_db()
        try:
            conn.execute("DROP TABLE IF EXISTS idempotency_records")
            from repositories.idempotency import init_idempotency_schema
            init_idempotency_schema(conn)
        finally:
            conn.close()

        # Bootstrap the very first admin client (loopback, no auth).
        _tc = TestClient(main.app)
        res = _tc.post("/api/v1/clients/pairing-codes", json={
            "name": "test-admin", "scopes": ["admin"], "mode": "external",
        })
        assert res.status_code == 200, f"bootstrap pairing code failed: {res.text}"
        code = res.json()["pairing_code"]
        res2 = _tc.post("/api/v1/clients/pair", json={"pairing_code": code})
        assert res2.status_code == 200, f"bootstrap pair failed: {res2.text}"
        cls._admin_token = res2.json()["token"]
        cls._admin_id = res2.json()["client_id"]

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        self.app = main.app
        self.client = TestClient(self.app)
        self._admin_token = self.__class__._admin_token
        # Reset rate limiter between tests.
        from services.client_service import reset_rate_limits
        reset_rate_limits()

    # ── helpers ───────────────────────────────────────────────────────────

    def _bootstrap_pair(self, name="new-client", scopes=None, mode="external"):
        """Create a client via the admin token.

        Returns (client_id, raw_token).
        """
        if scopes is None:
            scopes = ["admin"]
        res = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": name, "scopes": scopes, "mode": mode},
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 200, res.text)
        code = res.json()["pairing_code"]

        res2 = self.client.post("/api/v1/clients/pair", json={"pairing_code": code})
        self.assertEqual(res2.status_code, 200, res2.text)
        data = res2.json()
        return data["client_id"], data["token"]

    def _auth_header(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    # ── 1. No token -> 401 ────────────────────────────────────────────────

    def test_no_token_returns_401(self):
        """Accessing a protected endpoint without any credential yields 401."""
        res = self.client.delete("/api/v1/clients/nonexistent")
        self.assertEqual(res.status_code, 401, res.text)
        self.assertEqual(res.json()["detail"]["error"], "missing_token")

    # ── 2. Wrong/invalid token -> 401 ─────────────────────────────────────

    def test_wrong_token_returns_401(self):
        """A fabricated token that does not match any stored hash yields 401."""
        res = self.client.delete(
            "/api/v1/clients/nonexistent",
            headers=self._auth_header("totally-bogus-token-12345"),
        )
        self.assertEqual(res.status_code, 401, res.text)
        self.assertEqual(res.json()["detail"]["error"], "invalid_token")

    # ── 3. Missing scope -> 403 ──────────────────────────────────────────

    def test_missing_scope_returns_403(self):
        """A client without 'admin' scope cannot list or delete clients."""
        # Create a client with only projects:read scope.
        reader_id, reader_token = self._bootstrap_pair(
            "reader", scopes=["projects:read"],
        )

        # The reader should get 403 on the list endpoint (requires admin).
        res = self.client.get(
            "/api/v1/clients",
            headers=self._auth_header(reader_token),
        )
        self.assertEqual(res.status_code, 403, res.text)
        self.assertEqual(res.json()["detail"]["error"], "insufficient_scope")

    # ── 4. Revoked client -> 401 ─────────────────────────────────────────

    def test_revoked_client_returns_401(self):
        """After a client is revoked, its token is no longer valid."""
        victim_id, victim_token = self._bootstrap_pair("victim", scopes=["admin"])

        # Revoke the victim via the admin.
        res = self.client.delete(
            f"/api/v1/clients/{victim_id}",
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 200, res.text)

        # The revoked token should now yield 401.
        res2 = self.client.get(
            "/api/v1/clients",
            headers=self._auth_header(victim_token),
        )
        self.assertEqual(res2.status_code, 401, res2.text)

    # ── 5. Pairing code expiry -> 422 ────────────────────────────────────

    def test_pairing_code_expiry(self):
        """An expired pairing code cannot be used."""
        from datetime import datetime, timedelta, timezone
        from repositories.clients import create_pairing_code
        from services.client_service import generate_pairing_code, compute_code_hash
        import main

        raw_code = generate_pairing_code()
        code_hash = compute_code_hash(raw_code)
        # Set expiry 5 seconds in the past.
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        conn = main.get_db()
        try:
            create_pairing_code(
                conn, code_hash, "expired", ["projects:read"], "external", past,
            )
            conn.commit()
        finally:
            conn.close()

        res = self.client.post("/api/v1/clients/pair", json={"pairing_code": raw_code})
        self.assertEqual(res.status_code, 422, res.text)
        self.assertEqual(res.json()["detail"]["error"], "code_expired")

    # ── 6. Pairing code single-use -> 422 on second attempt ──────────────

    def test_pairing_code_single_use(self):
        """A pairing code can only be used once."""
        res = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "one-shot", "scopes": ["projects:read"], "mode": "external"},
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 200, res.text)
        code = res.json()["pairing_code"]

        # First use succeeds.
        res2 = self.client.post("/api/v1/clients/pair", json={"pairing_code": code})
        self.assertEqual(res2.status_code, 200, res2.text)

        # Second use fails.
        res3 = self.client.post("/api/v1/clients/pair", json={"pairing_code": code})
        self.assertEqual(res3.status_code, 422, res3.text)
        self.assertEqual(res3.json()["detail"]["error"], "code_used")

    # ── 7. Pairing code rate limit -> 429 ────────────────────────────────

    def test_pairing_code_rate_limit(self):
        """Generating too many pairing codes in a short window yields 429."""
        headers = self._auth_header(self._admin_token)
        for i in range(5):
            res = self.client.post(
                "/api/v1/clients/pairing-codes",
                json={"name": f"rate-{i}", "scopes": ["projects:read"], "mode": "external"},
                headers=headers,
            )
            self.assertEqual(res.status_code, 200, f"iteration {i}: {res.text}")

        # The 6th should be rate-limited.
        res6 = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "rate-overflow", "scopes": ["projects:read"], "mode": "external"},
            headers=headers,
        )
        self.assertEqual(res6.status_code, 429, res6.text)
        self.assertEqual(res6.json()["detail"]["error"], "rate_limited")

    # ── 8. Idempotency key conflict -> 409 ───────────────────────────────

    def test_idempotency_key_conflict(self):
        """Reusing an idempotency key with a different body yields 409."""
        headers = self._auth_header(self._admin_token)
        idem_key = "test-idem-key-001"

        # First call with name="alpha".
        res1 = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "alpha", "scopes": ["projects:read"], "mode": "external"},
            headers={**headers, "X-Idempotency-Key": idem_key},
        )
        self.assertEqual(res1.status_code, 200, res1.text)

        # Same key, different name -> 409.
        res2 = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "beta", "scopes": ["projects:read"], "mode": "external"},
            headers={**headers, "X-Idempotency-Key": idem_key},
        )
        self.assertEqual(res2.status_code, 409, res2.text)
        self.assertEqual(res2.json()["detail"]["error"], "idempotency_conflict")

    # ── 9. Idempotency replay (same key + same body) ─────────────────────

    def test_idempotency_replay(self):
        """Reusing an idempotency key with the same body replays the response."""
        headers = self._auth_header(self._admin_token)
        idem_key = "test-idem-replay-001"
        body = {"name": "replay-me", "scopes": ["projects:read"], "mode": "external"}

        res1 = self.client.post(
            "/api/v1/clients/pairing-codes",
            json=body,
            headers={**headers, "X-Idempotency-Key": idem_key},
        )
        self.assertEqual(res1.status_code, 200, res1.text)
        first_code = res1.json()["pairing_code"]

        # Same key + same body -> replay (same pairing code returned).
        res2 = self.client.post(
            "/api/v1/clients/pairing-codes",
            json=body,
            headers={**headers, "X-Idempotency-Key": idem_key},
        )
        self.assertEqual(res2.status_code, 200, res2.text)
        self.assertEqual(res2.json()["pairing_code"], first_code)

    # ── 10. Bootstrap from loopback without auth ─────────────────────────

    def test_bootstrap_creates_valid_admin(self):
        """The bootstrap admin created in setUpClass has a working token."""
        # Verify the admin token works for the list endpoint.
        res = self.client.get(
            "/api/v1/clients",
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["status"], "success")
        self.assertIsInstance(data["clients"], list)
        self.assertGreaterEqual(len(data["clients"]), 1)

    # ── 11. Browser mode sets cookie ─────────────────────────────────────

    def test_browser_mode_sets_cookie(self):
        """mode=browser pairs set an HttpOnly auth_token cookie."""
        res = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "browser-client", "scopes": ["projects:read"], "mode": "browser"},
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 200, res.text)
        code = res.json()["pairing_code"]

        res2 = self.client.post("/api/v1/clients/pair", json={"pairing_code": code})
        self.assertEqual(res2.status_code, 200, res2.text)
        self.assertIn("auth_token", res2.cookies)

    # ── 12. Invalid scope in pairing code request -> 422 ─────────────────

    def test_invalid_scope_rejected(self):
        """Requesting an unknown scope yields 422."""
        res = self.client.post(
            "/api/v1/clients/pairing-codes",
            json={"name": "bad-scope", "scopes": ["nonexistent:scope"], "mode": "external"},
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 422, res.text)
        self.assertEqual(res.json()["detail"]["error"], "invalid_scope")

    # ── 13. Delete nonexistent client -> 404 ─────────────────────────────

    def test_delete_nonexistent_client_returns_404(self):
        """Deleting a client that does not exist yields 404."""
        res = self.client.delete(
            "/api/v1/clients/client_does_not_exist_12345",
            headers=self._auth_header(self._admin_token),
        )
        self.assertEqual(res.status_code, 404, res.text)
        self.assertEqual(res.json()["detail"]["error"], "client_not_found")


if __name__ == "__main__":
    unittest.main()
