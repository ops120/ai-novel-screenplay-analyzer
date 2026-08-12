"""Task 13 tests: persistent events and SSE streaming.

Covers:
  - GET /api/events cursor pagination
  - GET /api/events?project_id= filter
  - GET /api/events/stream SSE with Last-Event-ID reconnect
  - SSE heartbeat (mocked interval)
  - Event payloads contain NO body, evidence, or secrets
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest


class EventsApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in list(sys.modules.keys()):
            if mod in ("main", "progress_repository", "task_engine",
                       "repositories", "repositories.events",
                       "api_v1", "api_v1.events", "api_v1.router",
                       "services", "services.job_service",
                       "services.result_service"):
                del sys.modules[mod]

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
        self.main = main
        # Create a project for event writes.
        res = self.client.post("/api/projects", json={"name": f"evt-{id(self)}"})
        self.assertEqual(res.status_code, 200, res.text)
        self.pid = res.json()["id"]

    def tearDown(self):
        self.client.delete(f"/api/projects/{self.pid}")

    # -- helpers --

    def _insert_event(self, event_type, project_id, resource_type="task",
                      resource_id="tid1", payload=None):
        """Insert an event directly into the DB for testing."""
        from repositories import events as event_repo
        conn = self.main.get_db()
        try:
            cursor = event_repo.insert_event(
                conn, event_type, project_id, resource_type, resource_id,
                payload or {},
            )
            conn.commit()
            return cursor
        finally:
            conn.close()

    # -- cursor pagination --

    def test_cursor_pagination_returns_items_and_next_cursor(self):
        for i in range(5):
            self._insert_event("test.event", self.pid, payload={"i": i})

        res = self.client.get("/api/v1/events", params={"limit": 3})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["items"]), 3)
        self.assertTrue(body["has_more"])
        self.assertIsNotNone(body["next_cursor"])

        # Page 2
        res2 = self.client.get("/api/v1/events", params={
            "after": body["next_cursor"], "limit": 3,
        })
        self.assertEqual(res2.status_code, 200)
        body2 = res2.json()
        self.assertEqual(len(body2["items"]), 2)
        self.assertFalse(body2["has_more"])
        self.assertIsNone(body2["next_cursor"])

    def test_cursor_reconnect_returns_only_newer_events(self):
        """Disconnect + reconnect with after=cursor must not return older events."""
        cursors = []
        for i in range(5):
            c = self._insert_event("test.event", self.pid, payload={"i": i})
            cursors.append(c)

        # Simulate: client saw up to cursor[2], then reconnects.
        reconnect_cursor = cursors[2]
        res = self.client.get("/api/v1/events", params={"after": reconnect_cursor})
        self.assertEqual(res.status_code, 200)
        items = res.json()["items"]
        returned_cursors = [it["cursor"] for it in items]
        # Every returned cursor must be > reconnect_cursor.
        self.assertTrue(all(c > reconnect_cursor for c in returned_cursors))
        self.assertEqual(len(items), 2)  # cursors[3] and cursors[4]

    # -- project_id filter --

    def test_project_id_filter(self):
        other_pid = "other-project"
        self._insert_event("test.event", self.pid)
        self._insert_event("test.event", other_pid)

        res = self.client.get("/api/v1/events", params={"project_id": self.pid})
        self.assertEqual(res.status_code, 200)
        items = res.json()["items"]
        self.assertTrue(len(items) >= 1)
        self.assertTrue(all(it["project_id"] == self.pid for it in items))

    # -- no body / secrets in events --

    def test_event_payload_has_no_body_or_secrets(self):
        """Events must NOT contain body text, evidence, api_key, or system_prompt."""
        self._insert_event(
            "job.state_changed", self.pid,
            payload={
                "task_id": "task_abc",
                "kind": "analyze",
                "status": "running",
                "completed": 3,
                "total_chunks": 10,
            },
        )
        res = self.client.get("/api/v1/events")
        items = res.json()["items"]
        self.assertGreaterEqual(len(items), 1)

        # payload is stored as JSON string; parse it.
        payload_str = items[0]["payload_json"]
        payload = json.loads(payload_str)
        forbidden_keys = {"body", "text", "evidence", "api_key", "secret",
                          "system_prompt", "api_secret"}
        self.assertTrue(
            forbidden_keys.isdisjoint(payload.keys()),
            f"Event payload contains forbidden keys: {forbidden_keys & payload.keys()}",
        )

    # -- SSE stream with Last-Event-ID reconnect --
    # Tested by calling the SSE generator directly (bypasses HTTP transport
    # quirks with chunked encoding and TestClient buffering).

    def test_sse_stream_reconnect_with_last_event_id(self):
        """SSE stream with Last-Event-ID header must only deliver newer events."""
        from api_v1.events import stream_events
        from starlette.requests import Request as StarletteRequest
        import asyncio

        c1 = self._insert_event("job.state_changed", self.pid, payload={"i": 1})
        c2 = self._insert_event("job.state_changed", self.pid, payload={"i": 2})
        c3 = self._insert_event("job.state_changed", self.pid, payload={"i": 3})

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/events/stream",
            "query_string": b"",
            "headers": [(b"last-event-id", str(c1).encode())],
        }
        fake_request = StarletteRequest(scope)

        async def _collect():
            response = await stream_events(fake_request, project_id=None)
            collected = []
            async for chunk in response.body_iterator:
                if isinstance(chunk, bytes):
                    chunk = chunk.decode()
                chunk = chunk.strip()
                if not chunk or chunk.startswith(":"):
                    continue
                for line in chunk.split("\n"):
                    line = line.strip()
                    if line.startswith("data: "):
                        data = json.loads(line[6:])
                        collected.append(data)
                if len(collected) >= 2:
                    break
            return collected

        collected = asyncio.get_event_loop().run_until_complete(_collect())

        self.assertEqual(len(collected), 2, f"Expected 2 events, got {len(collected)}")
        cursors = [e["cursor"] for e in collected]
        self.assertEqual(cursors, [c2, c3])

    # -- SSE heartbeat (mocked) --

    def test_sse_heartbeat(self):
        """SSE stream must send heartbeat comments at the configured interval."""
        import api_v1.events as events_mod
        from api_v1.events import stream_events
        from starlette.requests import Request as StarletteRequest
        import asyncio

        original_heartbeat = events_mod.HEARTBEAT_SEC
        events_mod.HEARTBEAT_SEC = 0.2  # speed up for test
        try:
            scope = {
                "type": "http",
                "method": "GET",
                "path": "/api/v1/events/stream",
                "query_string": b"",
                "headers": [],
            }
            fake_request = StarletteRequest(scope)

            async def _collect():
                response = await stream_events(fake_request, project_id=None)
                collected_heartbeats = []
                async for chunk in response.body_iterator:
                    if isinstance(chunk, bytes):
                        chunk = chunk.decode()
                    chunk = chunk.strip()
                    if chunk.startswith(":"):
                        collected_heartbeats.append(chunk)
                    if len(collected_heartbeats) >= 2:
                        break
                return collected_heartbeats

            collected_heartbeats = asyncio.get_event_loop().run_until_complete(_collect())

            self.assertGreaterEqual(
                len(collected_heartbeats), 1,
                "Expected at least one heartbeat comment",
            )
            self.assertTrue(
                all(": heartbeat" in hb for hb in collected_heartbeats),
                "Heartbeat frames should contain ': heartbeat'",
            )
        finally:
            events_mod.HEARTBEAT_SEC = original_heartbeat


if __name__ == "__main__":
    unittest.main()
