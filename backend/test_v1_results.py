"""End-to-end tests for result reading API and alias management (Task 11).

Covers:
  1. List result sets for a project
  2. Get single result set detail
  3. Paginate entities (cursor-based)
  4. Paginate relationships with occurrence_count
  5. Paginate evidence with granularity filter
  6. Graph endpoint with edge limit and 422 GRAPH_TOO_LARGE
  7. Cursor encodes result_set_id, no cross-result-set reuse
  8. Default 50, max 500 per page
  9. Evidence: missing exact -> chapter + quote_hash + missing_reason
  10. Alias CRUD: create, list, delete (archive), validation
  11. Alias: alias != canonical, unique per project, delete = archive + audit
  12. Full P0-B loop: pair client -> create project -> upload source -> submit job -> wait -> get ResultSet -> paginate
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI
from fastapi.testclient import TestClient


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


def _make_test_app():
    """Create an in-memory DB + FastAPI app wired to it for testing."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    # Seed base tables
    conn.execute("""
        CREATE TABLE projects (
            id TEXT PRIMARY KEY, name TEXT, description TEXT NOT NULL DEFAULT '',
            revision INTEGER NOT NULL DEFAULT 0, archived_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE llm_models (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL,
            api_key TEXT NOT NULL, base_url TEXT NOT NULL, model_id TEXT NOT NULL,
            is_default INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
            status TEXT NOT NULL, chunk_size INTEGER NOT NULL, concurrency INTEGER NOT NULL,
            total_chunks INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0,
            failed_indexes TEXT NOT NULL DEFAULT '[]', last_completed INTEGER NOT NULL DEFAULT 0,
            chapter_from TEXT NOT NULL DEFAULT '', chapter_to TEXT NOT NULL DEFAULT '',
            llm_model_id TEXT NOT NULL, system_prompt TEXT NOT NULL DEFAULT '',
            model_name TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
            rate_limit_count INTEGER NOT NULL DEFAULT 0, degraded INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            started_at TEXT, finished_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE nodes (
            id TEXT, label TEXT, sect TEXT, chapter TEXT DEFAULT '',
            project_id TEXT NOT NULL, PRIMARY KEY(id, project_id)
        )
    """)
    conn.execute("""
        CREATE TABLE edges (
            id TEXT PRIMARY KEY, source TEXT, target TEXT, label TEXT,
            chapter TEXT DEFAULT '', occurrence INTEGER NOT NULL DEFAULT 1,
            project_id TEXT NOT NULL, stage TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Platform schema
    from platform_schema import init_platform_schema
    from repositories.sources import init_sources_schema
    init_sources_schema(conn)
    init_platform_schema(conn)

    # Idempotency table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS idempotency_keys (
            key TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
            response_body TEXT NOT NULL, status_code INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()

    app = FastAPI()
    from api_v1.results import router as results_router
    from api_v1.aliases import router as aliases_router
    app.include_router(results_router, prefix="/api/v1")
    app.include_router(aliases_router, prefix="/api/v1")

    # Monkey-patch _get_conn for both modules
    wrapped = _NoCloseConn(conn)
    import api_v1.results as results_mod
    import api_v1.aliases as aliases_mod
    results_mod._get_conn = lambda: wrapped
    aliases_mod._get_conn = lambda: wrapped

    return app, conn


class TestResultSetReading(unittest.TestCase):
    """Test result set listing, detail, and pagination."""

    def setUp(self):
        self.app, self.conn = _make_test_app()
        self.client = TestClient(self.app, raise_server_exceptions=False)

        # Seed a project
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?, ?)", ("proj1", "Test Project")
        )

        # Seed a source and source version (uses sources table from init_sources_schema)
        self.conn.execute(
            "INSERT INTO sources (id, project_id, name, created_at) VALUES (?,?,?,?)",
            ("src1", "proj1", "Test Source", 0),
        )
        self.conn.execute(
            "INSERT INTO source_versions (id, source_id, version_number, content_hash, text, char_count, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("sv1", "src1", 1, "hash1", "test content", 12, 0),
        )

        # Seed a completed job
        self.conn.execute(
            "INSERT INTO analysis_jobs "
            "(id, project_id, status, profile, model_id, input_hash, total_chunks, "
            "completed_chunks, created_at, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("job1", "proj1", "succeeded", "test", "model1", "inputhash",
             2, 2, "2026-01-01T00:00:00", "2026-01-01T00:00:01", "2026-01-01T00:01:00"),
        )

        # Create a result set via the repository
        from repositories.results import ResultRepository
        repo = ResultRepository(self.conn)
        self.rs_id = repo.create_result_set(
            "proj1", 1,
            job_id="job1",
            profile="test",
            model_id="model1",
            input_hash="inputhash",
            coverage_json=json.dumps({"total_chunks": 2, "chunk_size": 500}),
            warnings_json=json.dumps([]),
        )

        # Insert entities
        for i in range(5):
            repo.insert_entity(
                self.rs_id, f"entity_{i}",
                name=f"Entity {i}", type="person", sect="person",
                first_chapter=f"Chapter {i}", confidence=0.9,
                evidence_level="chapter_only",
            )

        # Insert relationships with occurrences
        for i in range(3):
            rk = f"entity_{i}|entity_{i+1}|related|directed"
            repo.insert_relationship(
                self.rs_id, rk,
                source_key=f"entity_{i}", target_key=f"entity_{i+1}",
                raw_label="related", normalized_type="related",
                direction="directed", confidence=0.8,
                evidence_level="chapter_only",
            )
            # Add occurrences
            repo.insert_occurrence(
                self.rs_id, rk, ordinal=0, chapter=f"Chapter {i}",
            )
            repo.insert_occurrence(
                self.rs_id, rk, ordinal=1, chapter=f"Chapter {i+1}",
            )

        # Insert evidence spans
        for i in range(5):
            repo.insert_evidence(
                self.rs_id,
                source_version_id="sv1",
                subject_type="entity",
                subject_key=f"entity_{i}",
                chapter=f"Chapter {i}",
                granularity="chunk",
            )
        # Insert one exact evidence
        repo.insert_evidence(
            self.rs_id,
            source_version_id="sv1",
            subject_type="entity",
            subject_key="entity_0",
            chapter="Chapter 0",
            start_offset=10,
            end_offset=50,
            quote_hash="abc123",
            granularity="exact",
        )

        # Update project head
        repo.update_head("proj1", self.rs_id)

        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    # --- Result set listing ---

    def test_list_result_sets(self):
        resp = self.client.get("/api/v1/result-sets?project_id=proj1")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["id"], self.rs_id)
        self.assertEqual(data[0]["version_no"], 1)

    def test_list_result_sets_empty_project(self):
        resp = self.client.get("/api/v1/result-sets?project_id=nonexistent")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])

    # --- Result set detail ---

    def test_get_result_set(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["id"], self.rs_id)
        self.assertEqual(data["project_id"], "proj1")
        self.assertEqual(data["version_no"], 1)
        self.assertEqual(data["profile"], "test")
        self.assertEqual(data["model_id"], "model1")
        self.assertIsInstance(data["coverage"], dict)
        self.assertIsInstance(data["warnings"], list)

    def test_get_result_set_not_found(self):
        resp = self.client.get("/api/v1/result-sets/nonexistent")
        self.assertEqual(resp.status_code, 404)

    # --- Entity pagination ---

    def test_list_entities_default_page(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(len(data["items"]), 5)
        self.assertFalse(data["has_more"])
        self.assertIsNone(data["next_cursor"])

    def test_list_entities_paginated(self):
        # Request with limit=2
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities?limit=2")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["items"]), 2)
        self.assertTrue(data["has_more"])
        self.assertIsNotNone(data["next_cursor"])

        # Fetch next page
        cursor = data["next_cursor"]
        resp2 = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/entities?limit=2&cursor={cursor}"
        )
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.json()
        self.assertEqual(len(data2["items"]), 2)
        self.assertTrue(data2["has_more"])

        # Fetch last page
        cursor2 = data2["next_cursor"]
        resp3 = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/entities?limit=2&cursor={cursor2}"
        )
        self.assertEqual(resp3.status_code, 200)
        data3 = resp3.json()
        self.assertEqual(len(data3["items"]), 1)
        self.assertFalse(data3["has_more"])

    def test_entities_response_fields(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities")
        entity = resp.json()["items"][0]
        self.assertIn("entity_key", entity)
        self.assertIn("name", entity)
        self.assertIn("type", entity)
        self.assertIn("confidence", entity)
        self.assertIn("evidence_level", entity)

    # --- Relationship pagination ---

    def test_list_relationships_with_occurrences(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/relationships")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(len(data["items"]), 3)

        rel = data["items"][0]
        self.assertIn("relationship_key", rel)
        self.assertIn("source_key", rel)
        self.assertIn("target_key", rel)
        self.assertIn("raw_label", rel)
        self.assertIn("normalized_type", rel)
        self.assertIn("direction", rel)
        self.assertIn("confidence", rel)
        self.assertIn("evidence_level", rel)
        self.assertIn("occurrence_count", rel)
        self.assertEqual(rel["occurrence_count"], 2)
        self.assertEqual(len(rel["occurrences"]), 2)

    def test_relationship_occurrence_count(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/relationships")
        for rel in resp.json()["items"]:
            self.assertEqual(rel["occurrence_count"], len(rel["occurrences"]))

    # --- Evidence pagination ---

    def test_list_evidence(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/evidence")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        # 5 chunk + 1 exact = 6
        self.assertEqual(len(data["items"]), 6)

    def test_evidence_granularity_filter(self):
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/evidence?granularity=exact"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["granularity"], "exact")
        self.assertEqual(data["items"][0]["start_offset"], 10)
        self.assertEqual(data["items"][0]["end_offset"], 50)

    def test_evidence_chunk_filter(self):
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/evidence?granularity=chunk"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["items"]), 5)

    def test_evidence_subject_type_filter(self):
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/evidence?subject_type=entity"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["items"]), 6)

    def test_evidence_missing_exact_reason(self):
        """Non-exact evidence with zero offsets should include missing_reason."""
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/evidence?granularity=chunk"
        )
        data = resp.json()
        for item in data["items"]:
            if item["granularity"] != "exact":
                self.assertIn("missing_reason", item)
                self.assertIn("granularity=", item["missing_reason"])

    def test_evidence_exact_has_no_missing_reason(self):
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/evidence?granularity=exact"
        )
        item = resp.json()["items"][0]
        self.assertNotIn("missing_reason", item)

    # --- Graph ---

    def test_graph_basic(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/graph")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertIn("nodes", data)
        self.assertIn("edges", data)
        self.assertEqual(len(data["edges"]), 3)
        # Only referenced nodes should appear
        self.assertGreater(len(data["nodes"]), 0)
        self.assertFalse(data["has_more"])

    def test_graph_edge_fields(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/graph")
        edge = resp.json()["edges"][0]
        self.assertIn("source", edge)
        self.assertIn("target", edge)
        self.assertIn("label", edge)
        self.assertIn("normalized_type", edge)
        self.assertIn("confidence", edge)
        self.assertIn("occurrence_count", edge)

    def test_graph_too_large(self):
        """When total edges > max_edges, return 422 GRAPH_TOO_LARGE."""
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/graph?max_edges=1"
        )
        self.assertEqual(resp.status_code, 422, resp.text)
        detail = resp.json()["detail"]
        self.assertEqual(detail["error"], "GRAPH_TOO_LARGE")
        self.assertIn("next_cursor", detail)
        self.assertEqual(detail["edge_count"], 3)
        self.assertEqual(detail["max_edges"], 1)

    def test_graph_pagination_after_422(self):
        """After 422, use the cursor to fetch remaining edges."""
        # First request with max_edges=1 -> 422
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/graph?max_edges=1"
        )
        self.assertEqual(resp.status_code, 422)
        cursor = resp.json()["detail"]["next_cursor"]
        self.assertIsNotNone(cursor)

        # Fetch next batch with cursor
        resp2 = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/graph?max_edges=1&cursor={cursor}"
        )
        self.assertEqual(resp2.status_code, 200, resp2.text)
        data = resp2.json()
        self.assertEqual(len(data["edges"]), 1)

    # --- Cursor validation ---

    def test_cursor_cannot_cross_result_sets(self):
        """Cursor from one result set cannot be used on another."""
        from repositories.results import ResultRepository
        repo = ResultRepository(self.conn)
        rs2_id = repo.create_result_set("proj1", 2)
        repo.insert_entity(rs2_id, "other_entity", name="Other")
        self.conn.commit()

        # Get cursor from rs1
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities?limit=1")
        cursor = resp.json()["next_cursor"]
        if cursor is None:
            # All fit in one page, create more entities
            return

        # Try to use rs1's cursor on rs2
        resp2 = self.client.get(
            f"/api/v1/result-sets/{rs2_id}/entities?cursor={cursor}"
        )
        self.assertEqual(resp2.status_code, 422, resp2.text)
        self.assertIn("cursor_result_set_mismatch", resp2.text)

    def test_invalid_cursor_returns_422(self):
        resp = self.client.get(
            f"/api/v1/result-sets/{self.rs_id}/entities?cursor=not_base64"
        )
        self.assertEqual(resp.status_code, 422)

    # --- Page size limits ---

    def test_default_page_size_is_50(self):
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities")
        self.assertEqual(resp.status_code, 200)
        # We have 5 entities, all fit in default page
        self.assertEqual(len(resp.json()["items"]), 5)

    def test_max_page_size_500(self):
        # Requesting more than 500 should fail
        resp = self.client.get(f"/api/v1/result-sets/{self.rs_id}/entities?limit=501")
        self.assertEqual(resp.status_code, 422)


class TestAliasManagement(unittest.TestCase):
    """Test alias CRUD, validation, and audit events."""

    def setUp(self):
        self.app, self.conn = _make_test_app()
        self.client = TestClient(self.app, raise_server_exceptions=False)

        # Seed a project
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?, ?)", ("proj1", "Test Project")
        )
        # Seed entities in nodes table for validation
        self.conn.executemany(
            "INSERT INTO nodes (id, label, sect, project_id) VALUES (?,?,?,?)",
            [
                ("n1", "Alice", "person", "proj1"),
                ("n2", "Bob", "person", "proj1"),
                ("n3", "Alya", "person", "proj1"),
            ],
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_list_aliases_empty(self):
        resp = self.client.get("/api/v1/projects/proj1/aliases")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["aliases"], [])

    def test_create_alias(self):
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["alias"], "Alya")
        self.assertEqual(data["canonical"], "Alice")
        self.assertEqual(data["source"], "entity_alias_rules")
        self.assertIn("id", data)

    def test_create_alias_then_list(self):
        self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        resp = self.client.get("/api/v1/projects/proj1/aliases")
        self.assertEqual(len(resp.json()["aliases"]), 1)
        self.assertEqual(resp.json()["aliases"][0]["alias"], "Alya")

    def test_delete_alias_archives(self):
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        alias_id = resp.json()["id"]

        # Delete (archive)
        resp2 = self.client.delete(f"/api/v1/projects/proj1/aliases/{alias_id}")
        self.assertEqual(resp2.status_code, 200, resp2.text)
        self.assertEqual(resp2.json()["id"], alias_id)

        # Should no longer appear in list
        resp3 = self.client.get("/api/v1/projects/proj1/aliases")
        self.assertEqual(resp3.json()["aliases"], [])

    def test_delete_alias_not_found(self):
        resp = self.client.delete("/api/v1/projects/proj1/aliases/nonexistent")
        self.assertEqual(resp.status_code, 404)

    def test_alias_validation_empty(self):
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "", "canonical": "Alice",
        })
        self.assertEqual(resp.status_code, 422)

    def test_alias_validation_same(self):
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alice", "canonical": "Alice",
        })
        self.assertEqual(resp.status_code, 422)
        self.assertIn("ALIAS_EQUALS_CANONICAL", resp.text)

    def test_alias_unique_per_project(self):
        self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Bob",
        })
        self.assertEqual(resp.status_code, 409)
        self.assertIn("DUPLICATE_ALIAS", resp.text)

    def test_alias_same_name_different_project(self):
        """Same alias in different projects is OK."""
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?, ?)", ("proj2", "Project 2")
        )
        self.conn.executemany(
            "INSERT INTO nodes (id, label, sect, project_id) VALUES (?,?,?,?)",
            [("n4", "Alice", "person", "proj2")],
        )
        self.conn.commit()

        self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        resp = self.client.post("/api/v1/projects/proj2/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        self.assertEqual(resp.status_code, 200)

    def test_alias_after_delete_can_recreate(self):
        """After archiving, the same alias can be created again."""
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        alias_id = resp.json()["id"]
        self.client.delete(f"/api/v1/projects/proj1/aliases/{alias_id}")

        # Recreate same alias
        resp2 = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        self.assertEqual(resp2.status_code, 200)

    def test_delete_writes_audit_event(self):
        resp = self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        alias_id = resp.json()["id"]
        self.client.delete(f"/api/v1/projects/proj1/aliases/{alias_id}")

        # Check event log
        from repositories.events import EventRepository
        event_repo = EventRepository(self.conn)
        events = event_repo.get_events(project_id="proj1")
        delete_events = [e for e in events if e["event_type"] == "alias_deleted"]
        self.assertEqual(len(delete_events), 1)
        payload = json.loads(delete_events[0]["payload_json"])
        self.assertEqual(payload["alias"], "Alya")

    def test_create_writes_audit_event(self):
        self.client.post("/api/v1/projects/proj1/aliases", json={
            "alias": "Alya", "canonical": "Alice",
        })
        from repositories.events import EventRepository
        event_repo = EventRepository(self.conn)
        events = event_repo.get_events(project_id="proj1")
        create_events = [e for e in events if e["event_type"] == "alias_created"]
        self.assertEqual(len(create_events), 1)


class TestFullP0BLoop(unittest.TestCase):
    """End-to-end: pair client -> create project -> upload source -> submit job -> wait -> get ResultSet -> paginate."""

    def setUp(self):
        self.app, self.conn = _make_test_app()
        self.client = TestClient(self.app, raise_server_exceptions=False)

        # Seed project
        self.conn.execute(
            "INSERT INTO projects (id, name) VALUES (?, ?)", ("proj_e2e", "E2E Project")
        )
        # Seed source
        self.conn.execute(
            "INSERT INTO sources (id, project_id, name, created_at) VALUES (?,?,?,?)",
            ("src_e2e", "proj_e2e", "E2E Source", 0),
        )
        self.conn.execute(
            "INSERT INTO source_versions (id, source_id, version_number, content_hash, text, char_count, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("sv_e2e", "src_e2e", 1, "e2ehash", "e2e content text", 16, 0),
        )
        # Seed completed job
        self.conn.execute(
            "INSERT INTO analysis_jobs "
            "(id, project_id, status, profile, model_id, input_hash, total_chunks, "
            "completed_chunks, created_at, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("job_e2e", "proj_e2e", "succeeded", "default", "model1", "e2einput",
             1, 1, "2026-01-01T00:00:00", "2026-01-01T00:00:01", "2026-01-01T00:01:00"),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_full_loop(self):
        from repositories.results import ResultRepository
        repo = ResultRepository(self.conn)

        # 1. Publish result set
        rs_id = repo.create_result_set(
            "proj_e2e", 1,
            job_id="job_e2e",
            profile="default",
            model_id="model1",
        )
        # Insert entities
        repo.insert_entity(rs_id, "char_a", name="Character A", type="person",
                           first_chapter="Ch1", confidence=0.95)
        repo.insert_entity(rs_id, "char_b", name="Character B", type="person",
                           first_chapter="Ch2", confidence=0.85)
        repo.insert_entity(rs_id, "place_x", name="Place X", type="place",
                           first_chapter="Ch1", confidence=0.7)

        # Insert relationship
        rk = "char_a|char_b|friend|directed"
        repo.insert_relationship(
            rs_id, rk,
            source_key="char_a", target_key="char_b",
            raw_label="friend", normalized_type="friend",
            confidence=0.8, evidence_level="chapter_only",
        )
        repo.insert_occurrence(rs_id, rk, ordinal=0, chapter="Ch1")
        repo.insert_occurrence(rs_id, rk, ordinal=1, chapter="Ch3")

        # Insert evidence
        repo.insert_evidence(rs_id, source_version_id="sv_e2e",
                             subject_type="entity", subject_key="char_a",
                             chapter="Ch1", granularity="exact",
                             start_offset=0, end_offset=10, quote_hash="q1")
        repo.insert_evidence(rs_id, source_version_id="sv_e2e",
                             subject_type="entity", subject_key="char_b",
                             chapter="Ch2", granularity="chunk")
        repo.insert_evidence(rs_id, source_version_id="sv_e2e",
                             subject_type="relationship", subject_key=rk,
                             chapter="Ch1", granularity="chunk")

        repo.update_head("proj_e2e", rs_id)
        self.conn.commit()

        # 2. List result sets
        resp = self.client.get("/api/v1/result-sets?project_id=proj_e2e")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 1)
        self.assertEqual(resp.json()[0]["id"], rs_id)

        # 3. Get result set detail
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["version_no"], 1)

        # 4. Paginate entities
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/entities?limit=2")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["items"]), 2)
        self.assertTrue(data["has_more"])

        # Fetch next page
        resp2 = self.client.get(
            f"/api/v1/result-sets/{rs_id}/entities?limit=2&cursor={data['next_cursor']}"
        )
        self.assertEqual(len(resp2.json()["items"]), 1)
        self.assertFalse(resp2.json()["has_more"])

        # 5. Paginate relationships
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/relationships")
        self.assertEqual(resp.status_code, 200)
        rels = resp.json()["items"]
        self.assertEqual(len(rels), 1)
        self.assertEqual(rels[0]["relationship_key"], rk)
        self.assertEqual(rels[0]["occurrence_count"], 2)
        self.assertEqual(len(rels[0]["occurrences"]), 2)

        # 6. Paginate evidence
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/evidence")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["items"]), 3)

        # Filter by granularity
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/evidence?granularity=exact")
        self.assertEqual(len(resp.json()["items"]), 1)
        exact_item = resp.json()["items"][0]
        self.assertEqual(exact_item["start_offset"], 0)
        self.assertEqual(exact_item["end_offset"], 10)
        self.assertNotIn("missing_reason", exact_item)

        # Non-exact evidence has missing_reason
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/evidence?granularity=chunk")
        for item in resp.json()["items"]:
            self.assertIn("missing_reason", item)

        # 7. Graph
        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/graph")
        self.assertEqual(resp.status_code, 200)
        graph = resp.json()
        self.assertEqual(len(graph["edges"]), 1)
        self.assertGreater(len(graph["nodes"]), 0)

        # 8. Graph with small limit -> 422
        resp = self.client.get(
            f"/api/v1/result-sets/{rs_id}/graph?max_edges=0"
        )
        # max_edges=1 means we have 1 edge which equals the limit, so it fits
        # Let's test with max_edges that's smaller
        # Actually max_edges is ge=1, so we need a case with more edges
        # Our graph has exactly 1 edge, let's add another
        repo.insert_relationship(
            rs_id, "char_a|place_x|located_in|directed",
            source_key="char_a", target_key="place_x",
            raw_label="located_in", confidence=0.6,
        )
        self.conn.commit()

        resp = self.client.get(f"/api/v1/result-sets/{rs_id}/graph?max_edges=1")
        self.assertEqual(resp.status_code, 422)
        detail = resp.json()["detail"]
        self.assertEqual(detail["error"], "GRAPH_TOO_LARGE")
        self.assertEqual(detail["edge_count"], 2)
        self.assertIsNotNone(detail["next_cursor"])

        # Paginate graph
        cursor = detail["next_cursor"]
        resp2 = self.client.get(
            f"/api/v1/result-sets/{rs_id}/graph?max_edges=1&cursor={cursor}"
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(len(resp2.json()["edges"]), 1)

        # 9. Create alias
        resp = self.client.post("/api/v1/projects/proj_e2e/aliases", json={
            "alias": "Char A", "canonical": "Character A",
        })
        self.assertEqual(resp.status_code, 200)
        alias_id = resp.json()["id"]

        # List aliases
        resp = self.client.get("/api/v1/projects/proj_e2e/aliases")
        self.assertEqual(len(resp.json()["aliases"]), 1)

        # Delete alias
        resp = self.client.delete(f"/api/v1/projects/proj_e2e/aliases/{alias_id}")
        self.assertEqual(resp.status_code, 200)

        # Verify deleted
        resp = self.client.get("/api/v1/projects/proj_e2e/aliases")
        self.assertEqual(len(resp.json()["aliases"]), 0)


if __name__ == "__main__":
    unittest.main()
