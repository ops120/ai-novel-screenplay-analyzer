"""Route-level safety regressions for entity resolution."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

try:
    from test_project_description import _bootstrap_app, _import_main_with_db
except ModuleNotFoundError:  # root-level unittest invocation
    from backend.test_project_description import _bootstrap_app, _import_main_with_db


class EntityResolutionRouteSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(
            prefix="storymap_entity_routes_", suffix=".db", delete=False,
        )
        self.tmp.close()
        self.main = _import_main_with_db(self.tmp.name)
        self.main.init_db()
        self.client = _bootstrap_app(self.main)
        created = self.client.post("/api/projects", json={"name": "人物消歧测试"})
        self.assertEqual(created.status_code, 200, created.text)
        self.pid = created.json()["id"]

    def tearDown(self):
        self.client.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.tmp.name + suffix)
            except FileNotFoundError:
                pass

    def _raw_graph_rows(self):
        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            nodes = [dict(row) for row in conn.execute(
                "SELECT * FROM nodes WHERE project_id=? ORDER BY id", (self.pid,),
            )]
            edges = [dict(row) for row in conn.execute(
                "SELECT * FROM edges WHERE project_id=? ORDER BY id", (self.pid,),
            )]
            return nodes, edges
        finally:
            conn.close()

    def _put_text(self, text: str):
        response = self.client.put(
            f"/api/projects/{self.pid}/text",
            json={"text": text, "encoding": "utf-8"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _resolution_state(self):
        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            return dict(conn.execute(
                "SELECT * FROM entity_resolution_state WHERE project_id=?",
                (self.pid,),
            ).fetchone())
        finally:
            conn.close()

    def _seed_candidate(
        self,
        candidate_id: str,
        *,
        left_id: str = "n-lu",
        left_label: str = "鲁卫英",
        right_id: str = "n-xuan",
        right_label: str = "璇玑子",
        alias: str = "璇玑子",
    ):
        conn = self.main.get_db()
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO nodes (id,label,sect,project_id,chapter) "
                "VALUES (?,?,?,?,?)",
                [
                    (left_id, left_label, "天极门", self.pid, "第一章"),
                    (right_id, right_label, "天极门", self.pid, "第二章"),
                ],
            )
            self.main.entity_resolution.ensure_resolution_state(conn, self.pid)
            conn.execute(
                """INSERT INTO entity_resolution_candidates
                   (id,project_id,source_node_id,target_node_id,
                    suggested_canonical_node_id,alias,score,status,version,
                    created_at,updated_at)
                   VALUES (?,?,?,?,?,?,45,'pending',1,'now','now')""",
                (
                    candidate_id,
                    self.pid,
                    right_id,
                    left_id,
                    left_id,
                    alias,
                ),
            )
        finally:
            conn.close()

    def test_pending_resolution_endpoint_exists_for_an_empty_project(self):
        response = self.client.get(
            f"/api/projects/{self.pid}/entity-resolutions?status=pending",
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["projectId"], self.pid)
        self.assertEqual(body["items"], [])
        self.assertEqual(body["resolutionSummary"]["pending"], 0)

    def test_unknown_project_resolution_routes_return_structured_404(self):
        response = self.client.get(
            "/api/projects/missing/entity-resolutions?status=pending",
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["detail"]["error"], "project_not_found")

    def test_scan_route_completes_and_returns_the_versioned_list_contract(self):
        self._put_text("鲁卫英来访。")

        scanned = self.client.post(
            f"/api/projects/{self.pid}/entity-resolutions/scan",
        )
        listed = self.client.get(
            f"/api/projects/{self.pid}/entity-resolutions?status=pending",
        )

        self.assertEqual(scanned.status_code, 200, scanned.text)
        self.assertEqual(scanned.json()["status"], "success")
        self.assertEqual(scanned.json()["scan"]["status"], "completed")
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertIn("version", body)
        self.assertIn("projectGeneration", body)
        self.assertEqual(body["scan"]["status"], "completed")
        self.assertEqual(body["resolutionSummary"], body["summary"])

    def test_reject_stale_version_conflict_and_undo_by_resolution_id(self):
        self._seed_candidate("r-reject")

        rejected = self.client.patch(
            f"/api/projects/{self.pid}/entity-resolutions/r-reject",
            json={
                "action": "reject",
                "expected_version": 0,
                "reason": "原文显示为两人",
            },
        )
        stale = self.client.patch(
            f"/api/projects/{self.pid}/entity-resolutions/r-reject",
            json={"action": "reject", "expected_version": 0},
        )
        undone = self.client.post(
            f"/api/projects/{self.pid}/entity-resolutions/r-reject/undo",
            json={"expected_version": 1, "reason": "撤销误操作"},
        )

        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["resolution"]["status"], "rejected")
        self.assertEqual(rejected.json()["version"], 1)
        self.assertEqual(stale.status_code, 409, stale.text)
        detail = stale.json()["detail"]
        self.assertEqual(detail["error"], "resolution_version_conflict")
        self.assertEqual(detail["actual_version"], 1)
        self.assertEqual(undone.status_code, 200, undone.text)
        self.assertEqual(undone.json()["resolution"]["status"], "pending")
        self.assertEqual(undone.json()["version"], 2)

    def test_accept_can_register_a_stable_dao_name_alias(self):
        self._seed_candidate("r-accept")

        accepted = self.client.patch(
            f"/api/projects/{self.pid}/entity-resolutions/r-accept",
            json={
                "action": "accept",
                "expected_version": 0,
                "canonical_node_id": "n-xuan",
                "map_occurrence": True,
                "register_alias": True,
                "alias_kind": "dao_name",
                "override_blockers": False,
                "reason": "人工核对原文",
            },
        )

        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["resolution"]["status"], "accepted")
        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            alias = dict(conn.execute(
                "SELECT alias,alias_kind,canonical_node_id,active "
                "FROM entity_aliases WHERE project_id=?",
                (self.pid,),
            ).fetchone())
            mapping = dict(conn.execute(
                "SELECT source_node_id,canonical_node_id,active "
                "FROM entity_canonical_mappings WHERE project_id=?",
                (self.pid,),
            ).fetchone())
        finally:
            conn.close()
        self.assertEqual(alias["alias"], "璇玑子")
        self.assertEqual(alias["alias_kind"], "dao_name")
        self.assertEqual(alias["canonical_node_id"], "n-xuan")
        self.assertEqual(alias["active"], 1)
        self.assertEqual(mapping, {
            "source_node_id": "n-lu",
            "canonical_node_id": "n-xuan",
            "active": 1,
        })

    def test_accept_rejects_a_canonical_node_outside_the_candidate_pair(self):
        self._seed_candidate("r-invalid-root")

        response = self.client.patch(
            f"/api/projects/{self.pid}/entity-resolutions/r-invalid-root",
            json={
                "action": "accept",
                "expected_version": 0,
                "canonical_node_id": "unrelated-third-node",
                "map_occurrence": True,
            },
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(
            response.json()["detail"]["error"], "invalid_resolution_request",
        )

    def test_split_provisional_deactivates_all_requested_members_in_one_version(self):
        conn = self.main.get_db()
        try:
            conn.executemany(
                "INSERT INTO nodes (id,label,sect,project_id,chapter) VALUES (?,?,?,?,?)",
                [
                    ("raw-1", "同名人物", "甲门", self.pid, "第一章"),
                    ("raw-2", "同名人物", "乙门", self.pid, "第二章"),
                ],
            )
            self.main.entity_resolution.ensure_resolution_state(conn, self.pid)
            conn.execute(
                """INSERT INTO entity_provisional_names
                   (id,project_id,display_name,display_name_norm,active,version,created_at)
                   VALUES ('group-1',?,?,?,1,1,'now')""",
                (self.pid, "同名人物", "同名人物"),
            )
            conn.executemany(
                """INSERT INTO entity_provisional_memberships
                   (id,project_id,provisional_name_id,raw_node_id,active,version,created_at)
                   VALUES (?,?,'group-1',?,1,1,'now')""",
                [("member-1", self.pid, "raw-1"), ("member-2", self.pid, "raw-2")],
            )
        finally:
            conn.close()

        split = self.client.patch(
            f"/api/projects/{self.pid}/entity-resolutions/group-1",
            json={
                "action": "split_provisional",
                "expected_version": 0,
                "source_node_ids": ["raw-1", "raw-2"],
                "reason": "同名但不是同一人",
            },
        )

        self.assertEqual(split.status_code, 200, split.text)
        self.assertEqual(split.json()["version"], 1)
        conn = sqlite3.connect(self.tmp.name)
        try:
            active = conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships "
                "WHERE project_id=? AND active=1",
                (self.pid,),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(active, 0)

    def test_project_text_tracks_hash_revision_and_only_bumps_on_content_change(self):
        first = self._put_text("鲁卫英见到了璇玑子。")
        first_state = self._resolution_state()

        same = self._put_text("鲁卫英见到了璇玑子。")
        same_state = self._resolution_state()
        changed = self._put_text("鲁卫英自称璇玑子。")
        changed_state = self._resolution_state()

        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            row = dict(conn.execute(
                "SELECT text,revision,content_hash FROM project_text WHERE project_id=?",
                (self.pid,),
            ).fetchone())
        finally:
            conn.close()

        self.assertEqual(first["textRevision"], 1)
        self.assertEqual(same["textRevision"], 1)
        self.assertEqual(changed["textRevision"], 2)
        self.assertEqual(row["revision"], 2)
        self.assertEqual(row["content_hash"], self.main.entity_resolution.text_hash(row["text"]))
        self.assertEqual(same_state["project_generation"], first_state["project_generation"])
        self.assertGreater(changed_state["project_generation"], same_state["project_generation"])

    def test_http_analyze_persists_idempotent_raw_occurrences_and_directed_edges(self):
        text = "鲁卫英见到了璇玑子。"
        self._put_text(text)

        async def fake_analyze(_req):
            return self.main.AnalyzeResponse(
                nodes=[
                    self.main.AnalyzeNode(
                        id="left", label="鲁卫英", sect="天极门", start=0, end=3,
                    ),
                    self.main.AnalyzeNode(
                        id="right", label="璇玑子", sect="天极门", start=6, end=9,
                    ),
                ],
                edges=[
                    self.main.AnalyzeEdge(
                        source="left", target="right", label="邀约", start=0, end=9,
                    ),
                ],
            )

        request = {
            "model_id": "test-model",
            "system_prompt": "extract",
            "chunk_index": 0,
            "chunk_size": len(text),
            "chunk_chapter": "第一章",
        }
        with mock.patch.object(self.main, "_lookup_llm_model", return_value={}), \
                mock.patch.object(self.main, "_analyze_with_llm", side_effect=fake_analyze):
            first = self.client.post(f"/api/projects/{self.pid}/analyze", json=request)
            generation_after_first = self._resolution_state()["project_generation"]
            retry = self.client.post(f"/api/projects/{self.pid}/analyze", json=request)
            generation_after_retry = self._resolution_state()["project_generation"]

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(retry.status_code, 200, retry.text)
        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            nodes = conn.execute(
                "SELECT id,label FROM nodes WHERE project_id=? ORDER BY label", (self.pid,),
            ).fetchall()
            edges = conn.execute(
                "SELECT source,target,label,occurrence FROM edges WHERE project_id=?",
                (self.pid,),
            ).fetchall()
            node_occurrences = conn.execute(
                "SELECT COUNT(*) FROM entity_node_observations WHERE project_id=?",
                (self.pid,),
            ).fetchone()[0]
            edge_occurrences = conn.execute(
                "SELECT COUNT(*) FROM entity_edge_observations WHERE project_id=?",
                (self.pid,),
            ).fetchone()[0]
        finally:
            conn.close()

        labels = {row["id"]: row["label"] for row in nodes}
        self.assertEqual(len(nodes), 2)
        self.assertEqual(node_occurrences, 2)
        self.assertEqual(edge_occurrences, 1)
        self.assertEqual(len(edges), 1)
        self.assertEqual(labels[edges[0]["source"]], "鲁卫英")
        self.assertEqual(labels[edges[0]["target"]], "璇玑子")
        self.assertEqual(edges[0]["occurrence"], 1)
        self.assertEqual(generation_after_retry, generation_after_first)

    def test_inline_analysis_without_project_text_stays_compatible_but_disables_auto_mapping(self):
        async def fake_analyze(_req):
            return self.main.AnalyzeResponse(
                nodes=[self.main.AnalyzeNode(id="local", label="鲁卫英", start=0, end=3)],
                edges=[],
            )

        with mock.patch.object(self.main, "_lookup_llm_model", return_value={}), \
                mock.patch.object(self.main, "_analyze_with_llm", side_effect=fake_analyze), \
                mock.patch.object(
                    self.main.entity_resolution,
                    "apply_verified_alias",
                    wraps=self.main.entity_resolution.apply_verified_alias,
                ) as apply_alias:
            response = self.client.post(
                f"/api/projects/{self.pid}/analyze",
                json={
                    "model_id": "test-model",
                    "system_prompt": "extract",
                    "text": "鲁卫英来访",
                    "chunk_index": 0,
                    "chunk_size": 0,
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "success")
        self.assertEqual(response.json()["persistence"], "skipped_unanchored_inline")
        apply_alias.assert_not_called()

    def test_inline_text_only_strips_the_exact_injected_chapter_prefix(self):
        text = "[literal opening]\n鲁卫英来访"
        self._put_text(text)

        async def fake_analyze(_req):
            return self.main.AnalyzeResponse(
                nodes=[self.main.AnalyzeNode(id="opening", label="[", start=0, end=1)],
                edges=[],
            )

        with mock.patch.object(self.main, "_lookup_llm_model", return_value={}), \
                mock.patch.object(self.main, "_analyze_with_llm", side_effect=fake_analyze):
            response = self.client.post(
                f"/api/projects/{self.pid}/analyze",
                json={
                    "model_id": "test-model",
                    "system_prompt": "extract",
                    "text": text,
                    "chunk_index": 0,
                    "chunk_size": 0,
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        conn = sqlite3.connect(self.tmp.name)
        conn.row_factory = sqlite3.Row
        try:
            observation = dict(conn.execute(
                "SELECT anchored,global_start,global_end,quote "
                "FROM entity_node_observations WHERE project_id=?",
                (self.pid,),
            ).fetchone())
        finally:
            conn.close()
        self.assertEqual(observation, {
            "anchored": 1,
            "global_start": 0,
            "global_end": 1,
            "quote": "[",
        })

    def test_data_exposes_separate_raw_and_verified_resolved_views_with_matching_counts(self):
        conn = sqlite3.connect(self.tmp.name)
        try:
            conn.executemany(
                "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?,?,?,?)",
                [
                    ("n-lu", "鲁卫英", "天极门", "第一章", self.pid),
                    ("n-xuan", "璇玑子", "天极门", "第二章", self.pid),
                    ("n-nan", "南陇侯", "", "第二章", self.pid),
                ],
            )
            conn.executemany(
                "INSERT INTO edges (id,source,target,label,chapter,occurrence,project_id,stage) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    ("e1", "n-xuan", "n-nan", "相识", "第二章", 1, self.pid, ""),
                    ("e2", "n-lu", "n-nan", "相识", "第二章", 1, self.pid, ""),
                    ("e3", "n-nan", "n-lu", "邀约", "第一章", 1, self.pid, ""),
                ],
            )
            conn.execute(
                "INSERT INTO entity_resolution_candidates "
                "(id,project_id,source_node_id,target_node_id,status,version,created_at,updated_at) "
                "VALUES ('r1',?,?,?,'accepted',2,'now','now')",
                (self.pid, "n-xuan", "n-lu"),
            )
            conn.execute(
                "INSERT INTO entity_canonical_mappings "
                "(id,project_id,source_node_id,canonical_node_id,resolution_id,mapping_kind,active,version,created_at) "
                "VALUES ('m1',?,?,?,'r1','manual_identity',1,1,'now')",
                (self.pid, "n-xuan", "n-lu"),
            )
            conn.execute(
                "INSERT INTO entity_aliases "
                "(id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,source_resolution_id,active,version,created_at) "
                "VALUES ('a1',?,?,?,?, 'dao_name','manual','r1',1,1,'now')",
                (self.pid, "璇玑子", "璇玑子", "n-lu"),
            )
            conn.execute(
                "INSERT INTO entity_provisional_names "
                "(id,project_id,display_name,display_name_norm,active,version,created_at) "
                "VALUES ('g1',?,?,?,1,1,'now')",
                (self.pid, "南陇侯", "南陇侯"),
            )
            conn.execute(
                "INSERT INTO entity_provisional_memberships "
                "(id,project_id,provisional_name_id,raw_node_id,active,version,created_at) "
                "VALUES ('gm1',?,'g1','n-nan',1,1,'now')",
                (self.pid,),
            )
            conn.commit()
        finally:
            conn.close()

        resolved = self.client.get(f"/api/projects/{self.pid}/data")
        raw = self.client.get(f"/api/projects/{self.pid}/data?view=raw")
        projects = {item["id"]: item for item in self.client.get("/api/projects").json()}

        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(raw.status_code, 200, raw.text)
        resolved_body = resolved.json()
        raw_body = raw.json()
        self.assertEqual(len(raw_body["nodes"]), 3)
        self.assertEqual(len(raw_body["edges"]), 3)
        self.assertEqual(len(resolved_body["nodes"]), 2)
        self.assertEqual(len(resolved_body["edges"]), 2)
        self.assertEqual(resolved_body["canonicalNodeMap"]["n-xuan"], "n-lu")
        self.assertNotIn("n-nan", {
            source for source, target in resolved_body["canonicalNodeMap"].items()
            if source != target
        })
        self.assertEqual(
            resolved_body["provisionalDisplayGroupMap"], {"n-nan": "g1"},
        )
        directed = {
            (edge["source"], edge["target"], edge["label"]): edge["occurrence"]
            for edge in resolved_body["edges"]
        }
        self.assertEqual(directed[("n-lu", "g1", "相识")], 2)
        self.assertEqual(directed[("g1", "n-lu", "邀约")], 1)
        project = projects[self.pid]
        self.assertEqual(project["nodeCount"], len(resolved_body["nodes"]))
        self.assertEqual(project["edgeCount"], len(resolved_body["edges"]))

    def test_cleanup_is_non_destructive_and_preserves_directed_raw_facts(self):
        conn = sqlite3.connect(self.tmp.name)
        try:
            conn.executemany(
                "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?,?,?,?)",
                [
                    ("a1", "同名人物", "甲门", "第一章", self.pid),
                    ("a2", "同名人物", "乙门", "第二章", self.pid),
                    ("b", "见证人", "", "第一章", self.pid),
                ],
            )
            conn.executemany(
                "INSERT INTO edges (id,source,target,label,chapter,occurrence,project_id,stage) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    ("e-forward", "a1", "b", "师父", "第一章", 1, self.pid, "早期"),
                    ("e-reverse", "b", "a1", "徒弟", "第二章", 1, self.pid, "后期"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        before = self._raw_graph_rows()
        response = self.client.post(f"/api/projects/{self.pid}/cleanup")
        after = self._raw_graph_rows()

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(after, before)
        body = response.json()
        self.assertEqual(body["merged_nodes"], 0)
        self.assertEqual(body["merged_edges"], 0)
        self.assertEqual(body["removed_edges"], 0)
        self.assertEqual(body["raw_nodes_deleted"], 0)
        self.assertEqual(body["raw_edges_deleted"], 0)


if __name__ == "__main__":
    unittest.main()
