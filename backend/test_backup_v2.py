from __future__ import annotations

import copy
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from test_project_description import _bootstrap_app, _import_main_with_db


RESOLUTION_TABLES = (
    "entity_node_observations",
    "entity_edge_observations",
    "entity_resolution_evidence",
    "entity_aliases",
    "entity_canonical_mappings",
    "entity_resolution_candidates",
    "entity_resolution_events",
    "entity_resolution_state",
    "entity_resolution_scans",
    "entity_cannot_links",
    "entity_provisional_names",
    "entity_provisional_memberships",
    "entity_legacy_backfills",
)


class BackupV2Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(
            prefix="storymap_backup_v2_", suffix=".db", delete=False
        )
        tmp.close()
        self.db_path = tmp.name
        self.main = _import_main_with_db(self.db_path)
        self.main.init_db()
        self.client = _bootstrap_app(self.main)
        self.source_pid = "project_source"
        self._seed_source_project()

    def tearDown(self):
        try:
            self.client.close()
        except Exception:
            pass
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except FileNotFoundError:
                pass
            except PermissionError:
                pass

    def _connect(self):
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _seed_source_project(self):
        now = "2026-08-09T00:00:00+00:00"
        text = "鲁卫英又名璇玑子。两个路人同名却并非同一人。"
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO projects(id,name,description) VALUES (?,?,?)",
                (self.source_pid, "备份 v2 样例", "安全实体解析备份"),
            )
            conn.execute(
                """INSERT INTO project_text
                   (project_id,text,encoding,chars,updated_at,revision,content_hash)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    self.source_pid,
                    text,
                    "utf-8",
                    len(text),
                    123456,
                    1,
                    self.main.entity_resolution.text_hash(text),
                ),
            )
            nodes = [
                ("n_lu", "鲁卫英", "黄枫谷", "第一章"),
                ("n_xuan", "璇玑子", "黄枫谷", "第一章"),
                ("n_same_1", "路人", "", "第二章"),
                ("n_same_2", "路人", "", "第三章"),
            ]
            conn.executemany(
                "INSERT INTO nodes(id,label,sect,chapter,project_id) VALUES (?,?,?,?,?)",
                [(*row, self.source_pid) for row in nodes],
            )
            conn.executemany(
                """INSERT INTO edges
                   (id,source,target,label,chapter,occurrence,project_id,stage,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        "edge_forward",
                        "n_lu",
                        "n_xuan",
                        "授业",
                        "第一章",
                        1,
                        self.source_pid,
                        "练气",
                        now,
                    ),
                    (
                        "edge_reverse",
                        "n_xuan",
                        "n_lu",
                        "救命",
                        "第二章",
                        2,
                        self.source_pid,
                        "筑基",
                        now,
                    ),
                    (
                        "edge_same_label",
                        "n_same_1",
                        "n_same_2",
                        "误认",
                        "第三章",
                        1,
                        self.source_pid,
                        "",
                        now,
                    ),
                ],
            )
            conn.executemany(
                """INSERT INTO entity_node_observations
                   (occurrence_key,project_id,raw_node_id,local_id,surface,surface_norm,
                    sect,chapter,name_kind,text_revision,chunk_index,global_start,
                    global_end,quote,anchored,normalization_version,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        "node_obs_lu",
                        self.source_pid,
                        "n_lu",
                        "local_1",
                        "鲁卫英",
                        "鲁卫英",
                        "黄枫谷",
                        "第一章",
                        "proper_name",
                        1,
                        0,
                        0,
                        3,
                        "鲁卫英又名璇玑子",
                        1,
                        1,
                        now,
                    ),
                    (
                        "node_obs_xuan",
                        self.source_pid,
                        "n_xuan",
                        "local_2",
                        "璇玑子",
                        "璇玑子",
                        "黄枫谷",
                        "第一章",
                        "dao_name",
                        1,
                        0,
                        5,
                        8,
                        "鲁卫英又名璇玑子",
                        1,
                        1,
                        now,
                    ),
                ],
            )
            conn.execute(
                """INSERT INTO entity_edge_observations
                   (occurrence_key,project_id,raw_edge_id,source_raw_node_id,
                    target_raw_node_id,label,chapter,stage,text_revision,chunk_index,
                    global_start,global_end,quote,anchored,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "edge_obs_forward",
                    self.source_pid,
                    "edge_forward",
                    "n_lu",
                    "n_xuan",
                    "授业",
                    "第一章",
                    "练气",
                    1,
                    0,
                    0,
                    8,
                    "鲁卫英又名璇玑子",
                    1,
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO entity_resolution_evidence
                   (id,project_id,text_revision,chunk_index,global_start,global_end,
                    quote,quote_hash,pattern_id,assertion_mode,blockers_json,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "evidence_1",
                    self.source_pid,
                    1,
                    0,
                    0,
                    8,
                    "鲁卫英又名璇玑子",
                    "quote_hash",
                    "explicit_alias",
                    "identity",
                    "[]",
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO entity_resolution_candidates
                   (id,project_id,source_node_id,target_node_id,
                    suggested_canonical_node_id,alias,alias_kind,score,status,version,
                    scan_generation,auto_eligible,new_strong_evidence,evidence_json,
                    blockers_json,hard_constraints_json,reason_codes_json,text_revision,
                    resolver_version,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "candidate_1",
                    self.source_pid,
                    "n_xuan",
                    "n_lu",
                    "n_lu",
                    "璇玑子",
                    "dao_name",
                    100,
                    "accepted",
                    2,
                    1,
                    1,
                    0,
                    "[]",
                    "[]",
                    "[]",
                    '["explicit_alias"]',
                    1,
                    "safe-v1",
                    now,
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO entity_aliases
                   (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,
                    verified_by,evidence_id,source_resolution_id,active,version,
                    created_at,deactivated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "alias_1",
                    self.source_pid,
                    "璇玑子",
                    "璇玑子",
                    "n_lu",
                    "dao_name",
                    "manual",
                    "evidence_1",
                    "candidate_1",
                    1,
                    1,
                    now,
                    None,
                ),
            )
            conn.execute(
                """INSERT INTO entity_canonical_mappings
                   (id,project_id,source_node_id,canonical_node_id,resolution_id,
                    parent_resolution_id,mapping_kind,active,version,created_at,
                    deactivated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "mapping_1",
                    self.source_pid,
                    "n_xuan",
                    "n_lu",
                    "candidate_1",
                    None,
                    "manual_identity",
                    1,
                    1,
                    now,
                    None,
                ),
            )
            conn.execute(
                """INSERT INTO entity_cannot_links
                   (id,project_id,left_node_id,right_node_id,reason,evidence_id,
                    source_resolution_id,active,version,created_at,deactivated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "cannot_1",
                    self.source_pid,
                    "n_same_1",
                    "n_same_2",
                    "人工确认不同人",
                    "evidence_1",
                    "candidate_1",
                    1,
                    1,
                    now,
                    None,
                ),
            )
            conn.execute(
                """INSERT INTO entity_provisional_names
                   (id,project_id,display_name,display_name_norm,reason,active,
                    version,created_at,deactivated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    "provisional_1",
                    self.source_pid,
                    "路人（待核）",
                    "路人(待核)",
                    "same label",
                    1,
                    1,
                    now,
                    None,
                ),
            )
            conn.executemany(
                """INSERT INTO entity_provisional_memberships
                   (id,project_id,provisional_name_id,raw_node_id,active,version,
                    created_at,deactivated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                [
                    (
                        "membership_1",
                        self.source_pid,
                        "provisional_1",
                        "n_same_1",
                        0,
                        2,
                        now,
                        now,
                    ),
                    (
                        "membership_2",
                        self.source_pid,
                        "provisional_1",
                        "n_same_2",
                        1,
                        1,
                        now,
                        None,
                    ),
                ],
            )
            candidate_snapshot = dict(
                conn.execute(
                    "SELECT * FROM entity_resolution_candidates WHERE id='candidate_1'"
                ).fetchone()
            )
            mapping_snapshot = dict(
                conn.execute(
                    "SELECT * FROM entity_canonical_mappings WHERE id='mapping_1'"
                ).fetchone()
            )
            alias_snapshot = dict(
                conn.execute(
                    "SELECT * FROM entity_aliases WHERE id='alias_1'"
                ).fetchone()
            )
            accept_after = {
                "candidate": candidate_snapshot,
                "mapping_id": "mapping_1",
                "alias_id": "alias_1",
                "mapping": mapping_snapshot,
                "alias": alias_snapshot,
            }
            split_before = {
                "provisional_name_id": "provisional_1",
                "memberships": [
                    {
                        "id": "membership_1",
                        "provisional_name_id": "provisional_1",
                        "raw_node_id": "n_same_1",
                        "active": 1,
                        "version": 1,
                        "deactivated_at": None,
                    }
                ],
                "ownership": {
                    "id": "provisional_1",
                    "display_name": "路人（待核）",
                    "display_name_norm": "路人(待核)",
                    "active": 1,
                    "version": 1,
                    "deactivated_at": None,
                },
            }
            split_after = copy.deepcopy(split_before)
            split_after["memberships"][0].update(
                {"active": 0, "version": 2, "deactivated_at": now}
            )
            conn.executemany(
                """INSERT INTO entity_resolution_events
                   (id,project_id,candidate_id,action,before_json,after_json,actor,
                    reason,expected_version,resulting_version,active,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        "event_accept",
                        self.source_pid,
                        "candidate_1",
                        "accept",
                        "{}",
                        json.dumps(accept_after, ensure_ascii=False),
                        "user",
                        "confirmed",
                        0,
                        1,
                        1,
                        now,
                    ),
                    (
                        "event_split",
                        self.source_pid,
                        None,
                        "provisional_split",
                        json.dumps(split_before, ensure_ascii=False),
                        json.dumps(split_after, ensure_ascii=False),
                        "user",
                        "split mistaken occurrence",
                        1,
                        2,
                        1,
                        now,
                    ),
                ],
            )
            conn.execute(
                """INSERT INTO entity_resolution_state
                   (project_id,version,project_generation,generation,scan_status,
                    scan_error,resolver_version,text_revision,lock_owner,
                    lock_expires_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.source_pid,
                    2,
                    2,
                    1,
                    "complete",
                    "",
                    "safe-v1",
                    1,
                    None,
                    None,
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO entity_resolution_scans
                   (project_id,generation,status,owner_token,base_version,
                    text_revision,resolver_version,error,started_at,finished_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.source_pid,
                    1,
                    "complete",
                    "scan-owner",
                    0,
                    1,
                    "safe-v1",
                    "",
                    now,
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO entity_legacy_backfills
                   (project_id,text_revision,label_digest,status,patterns_scanned,
                    inserted_occurrences,completed_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (self.source_pid, 1, "digest_1", "complete", 4, 2, now),
            )
        finally:
            conn.close()

    def _plaintext_export(self):
        response = self.client.get(
            f"/api/projects/{self.source_pid}/export?format=plaintext"
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _rows(self, table, project_id):
        conn = self._connect()
        try:
            return [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM {table} WHERE project_id=?", (project_id,)
                ).fetchall()
            ]
        finally:
            conn.close()

    def test_plaintext_and_encrypted_export_are_schema_v2_and_complete(self):
        plaintext = self._plaintext_export()
        self.assertFalse(plaintext["encrypted"])
        self.assertEqual(plaintext["schema_version"], 2)
        self.assertEqual(plaintext["project_text"]["revision"], 1)
        self.assertEqual(
            set(plaintext["entity_resolution"]), set(RESOLUTION_TABLES)
        )
        self.assertTrue(
            all(plaintext["entity_resolution"][table] for table in RESOLUTION_TABLES)
        )

        encrypted = self.client.get(
            f"/api/projects/{self.source_pid}/export"
        ).json()
        self.assertTrue(encrypted["encrypted"])
        decrypted = self.main._decrypt_blob(encrypted["data"])
        self.assertEqual(decrypted["schema_version"], 2)
        self.assertEqual(decrypted["project_text"], plaintext["project_text"])
        self.assertEqual(decrypted["entity_resolution"], plaintext["entity_resolution"])

        restored = self.client.post("/api/projects/import", json=encrypted)
        self.assertEqual(restored.status_code, 200, restored.text)
        restored_pid = restored.json()["project_id"]
        self.assertEqual(len(self._rows("entity_resolution_events", restored_pid)), 2)
        self.assertEqual(len(self._rows("project_text", restored_pid)), 1)

    def test_encrypted_backup_larger_than_default_body_limit_can_be_restored(self):
        text = "x" * (8 * 1024 * 1024)
        conn = self._connect()
        try:
            conn.execute(
                """UPDATE project_text
                   SET text=?,chars=?,content_hash=? WHERE project_id=?""",
                (
                    text,
                    len(text),
                    self.main.entity_resolution.text_hash(text),
                    self.source_pid,
                ),
            )
        finally:
            conn.close()

        exported = self.client.get(f"/api/projects/{self.source_pid}/export")
        self.assertEqual(exported.status_code, 200, exported.text[:500])
        envelope = json.dumps(exported.json(), ensure_ascii=False).encode("utf-8")
        self.assertGreater(len(envelope), self.main.MAX_BODY_BYTES)

        restored = self.client.post(
            "/api/projects/import",
            content=envelope,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        restored_pid = restored.json()["project_id"]
        conn = self._connect()
        try:
            restored_chars = conn.execute(
                "SELECT length(text) FROM project_text WHERE project_id=?",
                (restored_pid,),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(restored_chars, len(text))

    def test_export_uses_one_consistent_read_snapshot(self):
        original = self.main._backup_project_rows
        raced = {"done": False}

        def insert_between_table_reads(conn, table, project_id):
            result = original(conn, table, project_id)
            if table == "nodes" and not raced["done"]:
                raced["done"] = True
                writer = self._connect()
                try:
                    writer.execute(
                        """INSERT INTO nodes(id,label,sect,chapter,project_id)
                           VALUES (?,?,?,?,?)""",
                        (
                            "concurrent_node",
                            "骞跺彂浜虹墿",
                            "",
                            "骞跺彂绔犺妭",
                            self.source_pid,
                        ),
                    )
                    writer.execute(
                        """INSERT INTO edges
                           (id,source,target,label,chapter,occurrence,project_id)
                           VALUES (?,?,?,?,?,?,?)""",
                        (
                            "concurrent_edge",
                            "n_lu",
                            "concurrent_node",
                            "骞跺彂鍏崇郴",
                            "骞跺彂绔犺妭",
                            1,
                            self.source_pid,
                        ),
                    )
                finally:
                    writer.close()
            return result

        with mock.patch.object(
            self.main, "_backup_project_rows", side_effect=insert_between_table_reads
        ):
            exported = self._plaintext_export()

        self.assertTrue(raced["done"])
        self.assertNotIn("concurrent_node", {row["id"] for row in exported["nodes"]})
        self.assertNotIn("concurrent_edge", {row["id"] for row in exported["edges"]})

    def test_decrypted_backup_root_must_still_be_an_object(self):
        token = self.main._encrypt_blob(["not", "an", "object"])
        response = self.client.post(
            "/api/projects/import", json={"encrypted": True, "data": token}
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_v2_round_trip_remaps_ids_and_preserves_directed_raw_facts(self):
        payload = self._plaintext_export()
        first = self.client.post("/api/projects/import", json=payload)
        second = self.client.post("/api/projects/import", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        first_pid = first.json()["project_id"]
        second_pid = second.json()["project_id"]
        self.assertNotEqual(first_pid, second_pid)

        source_node_ids = {row["id"] for row in payload["nodes"]}
        first_nodes = self._rows("nodes", first_pid)
        second_nodes = self._rows("nodes", second_pid)
        first_node_ids = {row["id"] for row in first_nodes}
        second_node_ids = {row["id"] for row in second_nodes}
        self.assertEqual(len(first_nodes), 4)
        self.assertEqual(sum(row["label"] == "路人" for row in first_nodes), 2)
        self.assertTrue(source_node_ids.isdisjoint(first_node_ids))
        self.assertTrue(first_node_ids.isdisjoint(second_node_ids))

        first_edges = self._rows("edges", first_pid)
        labels = {row["label"]: row for row in first_edges}
        self.assertEqual(len(first_edges), 3)
        self.assertNotEqual(labels["授业"]["source"], labels["救命"]["source"])
        self.assertEqual(labels["授业"]["source"], labels["救命"]["target"])
        self.assertEqual(labels["授业"]["target"], labels["救命"]["source"])
        self.assertEqual(labels["救命"]["chapter"], "第二章")
        self.assertEqual(labels["救命"]["occurrence"], 2)

        global_keys = {
            "entity_node_observations": "occurrence_key",
            "entity_edge_observations": "occurrence_key",
            "entity_resolution_evidence": "id",
            "entity_aliases": "id",
            "entity_canonical_mappings": "id",
            "entity_resolution_candidates": "id",
            "entity_resolution_events": "id",
            "entity_cannot_links": "id",
            "entity_provisional_names": "id",
            "entity_provisional_memberships": "id",
        }
        for table, key in global_keys.items():
            old_ids = {
                row[key] for row in payload["entity_resolution"][table]
            }
            first_ids = {row[key] for row in self._rows(table, first_pid)}
            second_ids = {row[key] for row in self._rows(table, second_pid)}
            self.assertTrue(old_ids.isdisjoint(first_ids), table)
            self.assertTrue(first_ids.isdisjoint(second_ids), table)

        imported_edge_ids = {row["id"] for row in first_edges}
        edge_observation = self._rows("entity_edge_observations", first_pid)[0]
        self.assertIn(edge_observation["raw_edge_id"], imported_edge_ids)
        self.assertIn(edge_observation["source_raw_node_id"], first_node_ids)
        self.assertIn(edge_observation["target_raw_node_id"], first_node_ids)

        imported_mapping = self._rows("entity_canonical_mappings", first_pid)[0]
        imported_alias = self._rows("entity_aliases", first_pid)[0]
        imported_event = next(
            row
            for row in self._rows("entity_resolution_events", first_pid)
            if row["action"] == "accept"
        )
        after = json.loads(imported_event["after_json"])
        self.assertIn(imported_mapping["source_node_id"], first_node_ids)
        self.assertIn(imported_mapping["canonical_node_id"], first_node_ids)
        self.assertEqual(after["mapping_id"], imported_mapping["id"])
        self.assertEqual(after["alias_id"], imported_alias["id"])
        self.assertEqual(after["candidate"]["project_id"], first_pid)

        conn = self._connect()
        try:
            authority = dict(
                conn.execute(
                    "SELECT * FROM project_text WHERE project_id=?", (first_pid,)
                ).fetchone()
            )
        finally:
            conn.close()
        self.assertEqual(authority["revision"], payload["project_text"]["revision"])
        self.assertEqual(authority["content_hash"], payload["project_text"]["content_hash"])

    def test_imported_split_event_remains_undoable_after_json_remap(self):
        imported = self.client.post(
            "/api/projects/import", json=self._plaintext_export()
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        pid = imported.json()["project_id"]
        split_event = next(
            row
            for row in self._rows("entity_resolution_events", pid)
            if row["action"] == "provisional_split"
        )
        state = self._rows("entity_resolution_state", pid)[0]
        conn = self._connect()
        try:
            result = self.main.entity_resolution.undo_resolution(
                conn,
                pid,
                split_event["id"],
                expected_version=state["version"],
                reason="round-trip undo",
            )
            memberships = [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM entity_provisional_memberships
                       WHERE project_id=? ORDER BY raw_node_id""",
                    (pid,),
                ).fetchall()
            ]
        finally:
            conn.close()
        self.assertEqual(result["version"], state["version"] + 1)
        self.assertTrue(all(row["active"] for row in memberships))

    def test_imported_accepted_decision_remains_undoable(self):
        imported = self.client.post(
            "/api/projects/import", json=self._plaintext_export()
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        pid = imported.json()["project_id"]
        accept_event = next(
            row
            for row in self._rows("entity_resolution_events", pid)
            if row["action"] == "accept"
        )
        state = self._rows("entity_resolution_state", pid)[0]
        conn = self._connect()
        try:
            result = self.main.entity_resolution.undo_resolution(
                conn,
                pid,
                accept_event["id"],
                expected_version=state["version"],
                reason="round-trip accepted decision undo",
            )
            candidate = conn.execute(
                "SELECT status FROM entity_resolution_candidates WHERE project_id=?",
                (pid,),
            ).fetchone()
            mapping = conn.execute(
                "SELECT active FROM entity_canonical_mappings WHERE project_id=?",
                (pid,),
            ).fetchone()
            alias = conn.execute(
                "SELECT active FROM entity_aliases WHERE project_id=?",
                (pid,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(result["version"], state["version"] + 1)
        self.assertEqual(candidate["status"], "undone")
        self.assertFalse(mapping["active"])
        self.assertFalse(alias["active"])

    def test_nested_event_json_snapshots_remap_their_encoded_references(self):
        payload = self._plaintext_export()
        events = payload["entity_resolution"]["entity_resolution_events"]
        accept = next(row for row in events if row["id"] == "event_accept")
        split = next(row for row in events if row["id"] == "event_split")
        split_before = json.loads(split["before_json"])
        split_before["event"] = {
            **accept,
            "after_json": json.dumps(
                {"mapping_id": "mapping_1", "alias_id": "alias_1"},
                ensure_ascii=False,
            ),
        }
        split["before_json"] = json.dumps(split_before, ensure_ascii=False)

        response = self.client.post("/api/projects/import", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        pid = response.json()["project_id"]
        imported_split = next(
            row
            for row in self._rows("entity_resolution_events", pid)
            if row["action"] == "provisional_split"
        )
        nested = json.loads(imported_split["before_json"])["event"]
        nested_after = json.loads(nested["after_json"])
        mapping_id = self._rows("entity_canonical_mappings", pid)[0]["id"]
        alias_id = self._rows("entity_aliases", pid)[0]["id"]
        self.assertEqual(nested_after["mapping_id"], mapping_id)
        self.assertEqual(nested_after["alias_id"], alias_id)

    def test_scan_event_membership_row_snapshots_are_remapped(self):
        payload = self._plaintext_export()
        membership = copy.deepcopy(
            payload["entity_resolution"]["entity_provisional_memberships"][0]
        )
        split = next(
            row
            for row in payload["entity_resolution"]["entity_resolution_events"]
            if row["action"] == "provisional_split"
        )
        for column in ("before_json", "after_json"):
            snapshot = json.loads(split[column])
            snapshot["members"] = [copy.deepcopy(membership)]
            split[column] = json.dumps(snapshot, ensure_ascii=False)

        response = self.client.post("/api/projects/import", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        pid = response.json()["project_id"]
        imported_event = next(
            row
            for row in self._rows("entity_resolution_events", pid)
            if row["action"] == "provisional_split"
        )
        imported_membership = next(
            row
            for row in self._rows("entity_provisional_memberships", pid)
            if not row["active"]
        )
        member_snapshot = json.loads(imported_event["after_json"])["members"][0]
        self.assertEqual(member_snapshot["id"], imported_membership["id"])
        self.assertEqual(member_snapshot["project_id"], pid)
        self.assertEqual(
            member_snapshot["provisional_name_id"],
            imported_membership["provisional_name_id"],
        )
        self.assertEqual(member_snapshot["raw_node_id"], imported_membership["raw_node_id"])

    def test_legacy_v1_defaults_resolution_empty_without_merging_raw_facts(self):
        legacy = {
            "project": {"name": "legacy"},
            "nodes": [
                {"id": "old_a", "label": "同名人", "chapter": "一"},
                {"id": "old_b", "label": "同名人", "chapter": "二"},
            ],
            "edges": [
                {
                    "source": "old_a",
                    "target": "old_b",
                    "label": "方向 A",
                    "chapter": "一",
                },
                {
                    "source": "old_b",
                    "target": "old_a",
                    "label": "方向 B",
                    "chapter": "二",
                },
            ],
        }
        response = self.client.post("/api/projects/import", json=legacy)
        self.assertEqual(response.status_code, 200, response.text)
        pid = response.json()["project_id"]
        nodes = self._rows("nodes", pid)
        edges = self._rows("edges", pid)
        self.assertEqual(len(nodes), 2)
        self.assertEqual(len(edges), 2)
        self.assertTrue({"old_a", "old_b"}.isdisjoint({row["id"] for row in nodes}))
        by_label = {row["label"]: row for row in edges}
        self.assertEqual(by_label["方向 A"]["source"], by_label["方向 B"]["target"])
        self.assertEqual(by_label["方向 A"]["target"], by_label["方向 B"]["source"])
        for table in RESOLUTION_TABLES:
            self.assertEqual(self._rows(table, pid), [])

    def test_legacy_v1_missing_node_reference_returns_422_and_rolls_back(self):
        legacy = {
            "project": {"name": "broken legacy"},
            "nodes": [{"id": "old_a", "label": "甲"}],
            "edges": [
                {"source": "old_a", "target": "missing", "label": "dangling"}
            ],
        }
        conn = self._connect()
        try:
            before = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        response = self.client.post("/api/projects/import", json=legacy)
        self.assertEqual(response.status_code, 422, response.text)
        conn = self._connect()
        try:
            after = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(after, before)

    def test_invalid_reference_cycle_and_alias_conflict_each_roll_back(self):
        exported = self._plaintext_export()
        invalid_payloads = []

        missing_ref = copy.deepcopy(exported)
        missing_ref["edges"][0]["target"] = "missing_node"
        invalid_payloads.append(("missing_ref", missing_ref))

        cycle = copy.deepcopy(exported)
        mapping = copy.deepcopy(
            cycle["entity_resolution"]["entity_canonical_mappings"][0]
        )
        original = cycle["entity_resolution"]["entity_canonical_mappings"][0]
        mapping["id"] = "mapping_cycle"
        mapping["source_node_id"] = original["canonical_node_id"]
        mapping["canonical_node_id"] = original["source_node_id"]
        cycle["entity_resolution"]["entity_canonical_mappings"].append(mapping)
        invalid_payloads.append(("mapping_cycle", cycle))

        alias_conflict = copy.deepcopy(exported)
        alias = copy.deepcopy(alias_conflict["entity_resolution"]["entity_aliases"][0])
        alias["id"] = "alias_conflict"
        alias["canonical_node_id"] = "n_xuan"
        alias_conflict["entity_resolution"]["entity_aliases"].append(alias)
        invalid_payloads.append(("alias_conflict", alias_conflict))

        forged_alias_norm = copy.deepcopy(exported)
        alias = copy.deepcopy(
            forged_alias_norm["entity_resolution"]["entity_aliases"][0]
        )
        alias["id"] = "alias_forged_norm"
        alias["canonical_node_id"] = "n_xuan"
        alias["alias_norm"] = "forged-to-bypass-owner-check"
        forged_alias_norm["entity_resolution"]["entity_aliases"].append(alias)
        invalid_payloads.append(("forged_alias_norm", forged_alias_norm))

        late_integrity_failure = copy.deepcopy(exported)
        membership = copy.deepcopy(
            late_integrity_failure["entity_resolution"][
                "entity_provisional_memberships"
            ][1]
        )
        membership["id"] = "membership_duplicate_active"
        late_integrity_failure["entity_resolution"][
            "entity_provisional_memberships"
        ].append(membership)
        invalid_payloads.append(("late_integrity_failure", late_integrity_failure))

        conn = self._connect()
        try:
            before = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        for label, payload in invalid_payloads:
            with self.subTest(label=label):
                response = self.client.post("/api/projects/import", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(
                    response.json()["detail"]["error"], "invalid_backup"
                )
                conn = self._connect()
                try:
                    after = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
                finally:
                    conn.close()
                self.assertEqual(after, before)

    def test_v2_rejects_an_omitted_required_reference_and_rolls_back(self):
        payload = self._plaintext_export()
        del payload["edges"][0]["target"]
        conn = self._connect()
        try:
            before = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        response = self.client.post("/api/projects/import", json=payload)
        self.assertEqual(response.status_code, 422, response.text)
        conn = self._connect()
        try:
            after = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(after, before)

    def test_v2_rejects_invalid_event_snapshot_references_and_shapes(self):
        exported = self._plaintext_export()
        invalid_reference = copy.deepcopy(exported)
        accept = next(
            row
            for row in invalid_reference["entity_resolution"][
                "entity_resolution_events"
            ]
            if row["action"] == "accept"
        )
        after = json.loads(accept["after_json"])
        after["mapping_id"] = 123
        accept["after_json"] = json.dumps(after)

        missing_required_reference = copy.deepcopy(exported)
        accept_with_null = next(
            row
            for row in missing_required_reference["entity_resolution"][
                "entity_resolution_events"
            ]
            if row["action"] == "accept"
        )
        null_after = json.loads(accept_with_null["after_json"])
        null_after["mapping"]["canonical_node_id"] = None
        accept_with_null["after_json"] = json.dumps(null_after)

        invalid_shape = copy.deepcopy(exported)
        invalid_shape["entity_resolution"]["entity_resolution_events"][0][
            "before_json"
        ] = "[]"

        conn = self._connect()
        try:
            before = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()
        for label, payload in (
            ("non_string_reference", invalid_reference),
            ("missing_required_reference", missing_required_reference),
            ("snapshot_not_object", invalid_shape),
        ):
            with self.subTest(label=label):
                response = self.client.post("/api/projects/import", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                conn = self._connect()
                try:
                    after_count = conn.execute(
                        "SELECT COUNT(*) FROM projects"
                    ).fetchone()[0]
                finally:
                    conn.close()
                self.assertEqual(after_count, before)

    def test_v2_rejects_truncated_schema_instead_of_defaulting_tables_empty(self):
        exported = self._plaintext_export()
        missing_resolution = copy.deepcopy(exported)
        del missing_resolution["entity_resolution"]
        missing_table = copy.deepcopy(exported)
        del missing_table["entity_resolution"]["entity_resolution_scans"]
        missing_authority = copy.deepcopy(exported)
        del missing_authority["project_text"]

        for label, payload in (
            ("entity_resolution", missing_resolution),
            ("resolution_table", missing_table),
            ("project_text", missing_authority),
        ):
            with self.subTest(label=label):
                response = self.client.post("/api/projects/import", json=payload)
                self.assertEqual(response.status_code, 422, response.text)

    def test_v2_only_fields_cannot_be_downgraded_into_lossy_v1_import(self):
        exported = self._plaintext_export()
        missing_version = copy.deepcopy(exported)
        del missing_version["schema_version"]
        explicit_v1 = copy.deepcopy(exported)
        explicit_v1["schema_version"] = 1

        for label, payload in (
            ("missing_version", missing_version),
            ("explicit_v1", explicit_v1),
        ):
            with self.subTest(label=label):
                response = self.client.post("/api/projects/import", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(
                    response.json()["detail"]["error"], "invalid_payload"
                )

    def test_v2_rejects_unknown_tables_columns_and_row_limit_before_writes(self):
        exported = self._plaintext_export()
        unknown_table = copy.deepcopy(exported)
        unknown_table["entity_resolution"]["sqlite_master"] = []
        unknown_column = copy.deepcopy(exported)
        unknown_column["nodes"][0]["not_a_real_column"] = "unsafe"
        invalid_scalar = copy.deepcopy(exported)
        invalid_scalar["entity_resolution"]["entity_aliases"][0][
            "alias_norm"
        ] = ["not", "a", "sqlite", "scalar"]
        invalid_text_scalar = copy.deepcopy(exported)
        invalid_text_scalar["project_text"]["encoding"] = ["utf-8"]

        limits = dict(self.main.BACKUP_TABLE_ROW_LIMITS)
        limits["nodes"] = 1
        cases = [
            ("unknown_table", unknown_table, None),
            ("unknown_column", unknown_column, None),
            ("invalid_scalar", invalid_scalar, None),
            ("invalid_text_scalar", invalid_text_scalar, None),
            ("row_limit", exported, limits),
        ]
        for label, payload, patched_limits in cases:
            with self.subTest(label=label):
                context = (
                    mock.patch.object(
                        self.main, "BACKUP_TABLE_ROW_LIMITS", patched_limits
                    )
                    if patched_limits is not None
                    else mock.patch.object(
                        self.main,
                        "BACKUP_TABLE_ROW_LIMITS",
                        self.main.BACKUP_TABLE_ROW_LIMITS,
                    )
                )
                with context:
                    response = self.client.post("/api/projects/import", json=payload)
                self.assertEqual(response.status_code, 422, response.text)

    def test_project_delete_cascades_all_v2_rows(self):
        imported = self.client.post(
            "/api/projects/import", json=self._plaintext_export()
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        pid = imported.json()["project_id"]
        response = self.client.delete(f"/api/projects/{pid}")
        self.assertEqual(response.status_code, 200, response.text)
        conn = self._connect()
        try:
            for table in (
                "project_text",
                "nodes",
                "edges",
                *RESOLUTION_TABLES,
            ):
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (pid,)
                ).fetchone()[0]
                self.assertEqual(count, 0, table)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
