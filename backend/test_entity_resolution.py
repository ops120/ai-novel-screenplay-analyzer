from __future__ import annotations

import os
import copy
import sqlite3
import sys
import tempfile
import unittest


BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

try:
    import entity_resolution as er
except ModuleNotFoundError:
    er = None


def make_db(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        "CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, description TEXT DEFAULT '')"
    )
    conn.execute(
        """CREATE TABLE nodes (
            id TEXT,
            label TEXT,
            sect TEXT,
            chapter TEXT DEFAULT '',
            project_id TEXT NOT NULL,
            PRIMARY KEY (id, project_id),
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE edges (
            id TEXT PRIMARY KEY,
            source TEXT,
            target TEXT,
            label TEXT,
            chapter TEXT DEFAULT '',
            occurrence INTEGER NOT NULL DEFAULT 1,
            project_id TEXT NOT NULL,
            stage TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE project_text (
            project_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            content_hash TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute("INSERT INTO projects (id, name) VALUES ('p1', '项目一')")
    conn.execute("INSERT INTO projects (id, name) VALUES ('p2', '项目二')")
    return conn


@unittest.skipIf(er is None, "entity_resolution module has not been implemented")
class SchemaAndStableIdTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_schema_is_idempotent_and_separates_aliases_from_mappings(self):
        er.init_schema(self.conn)
        er.init_schema(self.conn)

        tables = {
            row["name"]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertTrue(
            {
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
            }.issubset(tables)
        )

        indexes = {
            row["name"]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        self.assertIn("uq_entity_alias_active_owner", indexes)
        self.assertIn("uq_entity_mapping_active_source", indexes)
        self.assertIn("idx_entity_evidence_offsets", indexes)
        candidate_columns = {
            row["name"]
            for row in self.conn.execute(
                "PRAGMA table_info(entity_resolution_candidates)"
            )
        }
        self.assertTrue({"text_revision", "resolver_version"}.issubset(candidate_columns))

    def test_candidate_snapshot_columns_migrate_additively_for_existing_rows(self):
        self.conn.execute(
            """CREATE TABLE entity_resolution_candidates (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                source_node_id TEXT NOT NULL, target_node_id TEXT NOT NULL,
                suggested_canonical_node_id TEXT, alias TEXT NOT NULL DEFAULT '',
                alias_kind TEXT, score INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
                scan_generation INTEGER NOT NULL DEFAULT 0,
                auto_eligible INTEGER NOT NULL DEFAULT 0,
                new_strong_evidence INTEGER NOT NULL DEFAULT 0,
                evidence_json TEXT NOT NULL DEFAULT '[]',
                blockers_json TEXT NOT NULL DEFAULT '[]',
                hard_constraints_json TEXT NOT NULL DEFAULT '[]',
                reason_codes_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        self.conn.execute(
            """INSERT INTO entity_resolution_candidates
               (id,project_id,source_node_id,target_node_id,status,created_at,updated_at)
               VALUES ('legacy','p1','a','b','pending','t','t')"""
        )

        er.init_schema(self.conn)

        migrated = self.conn.execute(
            "SELECT text_revision,resolver_version FROM entity_resolution_candidates "
            "WHERE id='legacy'"
        ).fetchone()
        self.assertEqual(tuple(migrated), (0, ""))

    def test_project_delete_cascades_every_resolution_record(self):
        er.init_schema(self.conn)
        er.ensure_resolution_state(self.conn, "p1")
        self.conn.execute(
            """INSERT INTO entity_resolution_candidates
               (id, project_id, source_node_id, target_node_id, score, status,
                version, scan_generation, evidence_json, blockers_json,
                hard_constraints_json, reason_codes_json, created_at, updated_at)
               VALUES ('c1','p1','raw_a','raw_b',45,'pending',1,0,'[]','[]','[]','[]','t','t')"""
        )

        self.conn.execute("DELETE FROM projects WHERE id='p1'")

        remaining = self.conn.execute(
            "SELECT COUNT(*) AS n FROM entity_resolution_candidates WHERE project_id='p1'"
        ).fetchone()["n"]
        state = self.conn.execute(
            "SELECT COUNT(*) AS n FROM entity_resolution_state WHERE project_id='p1'"
        ).fetchone()["n"]
        self.assertEqual((remaining, state), (0, 0))

    def test_alias_normalization_is_conservative(self):
        self.assertEqual(er.normalize_alias("  璇  玑子  "), "璇 玑子")
        self.assertEqual(er.normalize_alias("Ａｌｉｃｅ"), "alice")
        self.assertEqual(er.normalize_alias("韩立（韩道友）"), "韩立(韩道友)")
        self.assertNotEqual(er.normalize_alias("璇玑子"), er.normalize_alias("璇玑真人"))

    def test_node_occurrence_id_is_stable_and_revision_scoped(self):
        first = er.stable_node_occurrence_key(
            "p1", 3, 120, 123, er.normalize_alias("璇玑子")
        )
        retry = er.stable_node_occurrence_key(
            "p1", 3, 120, 123, er.normalize_alias("璇玑子")
        )
        changed_revision = er.stable_node_occurrence_key(
            "p1", 4, 120, 123, er.normalize_alias("璇玑子")
        )
        self.assertEqual(first, retry)
        self.assertNotEqual(first, changed_revision)

    def test_node_occurrence_id_cannot_depend_on_local_id_or_array_order(self):
        # local_id and response-array ordinal are intentionally absent from the API.
        before = er.stable_node_occurrence_key("p1", 3, 120, 123, "璇玑子")
        after_local_ids_and_order_change = er.stable_node_occurrence_key(
            "p1", 3, 120, 123, "璇玑子"
        )
        self.assertEqual(before, after_local_ids_and_order_change)

    def test_edge_occurrence_id_preserves_direction(self):
        forward = er.stable_edge_occurrence_key(
            "p1", 3, 120, 140, "raw_a", "raw_b", "师徒"
        )
        reverse = er.stable_edge_occurrence_key(
            "p1", 3, 120, 140, "raw_b", "raw_a", "师徒"
        )
        self.assertNotEqual(forward, reverse)


class ModulePresenceRedTest(unittest.TestCase):
    def test_entity_resolution_module_exists(self):
        self.assertIsNotNone(er, "entity_resolution.py must be created after this RED test")

    def test_generated_ids_do_not_rely_on_wall_clock_uniqueness(self):
        original = er.time.time_ns
        er.time.time_ns = lambda: 123456789
        try:
            first = er._new_id("resolution_event_", "p1", "c1", "reject")
            second = er._new_id("resolution_event_", "p1", "c1", "reject")
        finally:
            er.time.time_ns = original
        self.assertNotEqual(first, second)


class StrictEvidenceAndScoringTests(unittest.TestCase):
    def test_reusable_alias_taxonomy_is_exactly_the_six_stable_name_kinds(self):
        self.assertEqual(
            er.REUSABLE_ALIAS_KINDS,
            {
                "proper_name",
                "birth_name",
                "childhood_name",
                "courtesy_name",
                "dharma_name",
                "dao_name",
            },
        )

    def test_same_clause_whitelist_identity_is_auto_eligible_with_offsets(self):
        text = "南陇侯说道。鲁卫英，道号璇玑子。众人点头。"
        chunk_start = text.index("鲁卫英")
        chunk = "鲁卫英，道号璇玑子。"

        evidence = er.find_strict_identity_evidence(
            text,
            text_revision=7,
            chunk_start=chunk_start,
            raw_chunk_text=chunk,
            left_name="鲁卫英",
            right_name="璇玑子",
        )

        self.assertIsNotNone(evidence)
        self.assertTrue(evidence["auto_eligible"])
        self.assertEqual(evidence["pattern_id"], "DIRECT_DAO_NAME")
        self.assertEqual(evidence["alias_kind"], "dao_name")
        self.assertEqual(
            text[evidence["global_start"] : evidence["global_end"]],
            evidence["quote"],
        )
        self.assertEqual(evidence["text_revision"], 7)

    def test_names_in_different_clauses_or_plain_cooccurrence_are_not_direct(self):
        separated = "鲁卫英走入谷中。璇玑子随后开口。"
        plain = "鲁卫英看向璇玑子，两人都没有说话。"
        self.assertIsNone(
            er.find_strict_identity_evidence(
                separated,
                text_revision=1,
                chunk_start=0,
                raw_chunk_text=separated,
                left_name="鲁卫英",
                right_name="璇玑子",
            )
        )
        self.assertIsNone(
            er.find_strict_identity_evidence(
                plain,
                text_revision=1,
                chunk_start=0,
                raw_chunk_text=plain,
                left_name="鲁卫英",
                right_name="璇玑子",
            )
        )

    def test_equivalence_requires_the_right_name_to_end_the_identity_predicate(self):
        rejected = [
            ("鲁卫英就是璇玑子的朋友。", "鲁卫英", "璇玑子"),
            ("鲁卫英就是璇玑子口中的凶手。", "鲁卫英", "璇玑子"),
            ("甲就是乙的师父。", "甲", "乙"),
            ("青木正是玄石口中的叛徒。", "青木", "玄石"),
        ]
        for text, left, right in rejected:
            with self.subTest(text=text):
                evidence = er.find_strict_identity_evidence(
                    text,
                    text_revision=1,
                    chunk_start=0,
                    raw_chunk_text=text,
                    left_name=left,
                    right_name=right,
                )
                self.assertTrue(evidence is None or not evidence["auto_eligible"])

        direct = "鲁卫英就是璇玑子。"
        evidence = er.find_strict_identity_evidence(
            direct,
            text_revision=1,
            chunk_start=0,
            raw_chunk_text=direct,
            left_name="鲁卫英",
            right_name="璇玑子",
        )
        self.assertIsNotNone(evidence)
        self.assertTrue(evidence["auto_eligible"])

    def test_third_party_attribution_is_review_only_but_narrator_assertion_is_auto(self):
        for text in (
            "韩立说：鲁卫英就是璇玑子。",
            "南陇侯告诉韩立，鲁卫英就是璇玑子。",
            "掌门介绍道：青木就是玄石。",
        ):
            left, right = (
                ("青木", "玄石") if "青木" in text else ("鲁卫英", "璇玑子")
            )
            with self.subTest(text=text):
                evidence = er.find_strict_identity_evidence(
                    text,
                    text_revision=1,
                    chunk_start=0,
                    raw_chunk_text=text,
                    left_name=left,
                    right_name=right,
                )
                self.assertIsNotNone(evidence)
                self.assertFalse(evidence["auto_eligible"])
                self.assertIn("third_party_attribution", evidence["blockers"])

        direct = "鲁卫英就是璇玑子。"
        evidence = er.find_strict_identity_evidence(
            direct,
            text_revision=1,
            chunk_start=0,
            raw_chunk_text=direct,
            left_name="鲁卫英",
            right_name="璇玑子",
        )
        self.assertTrue(evidence["auto_eligible"])

    def test_misrecognition_reported_speech_and_self_claim_block_auto(self):
        samples = {
            "众人误以为鲁卫英就是璇玑子。": "误以为",
            "据称鲁卫英就是璇玑子。": "据称",
            "鲁卫英自称就是璇玑子。": "自称",
            "所谓鲁卫英就是璇玑子。": "所谓",
        }
        for text, blocker in samples.items():
            with self.subTest(blocker=blocker):
                evidence = er.find_strict_identity_evidence(
                    text,
                    text_revision=2,
                    chunk_start=0,
                    raw_chunk_text=text,
                    left_name="鲁卫英",
                    right_name="璇玑子",
                )
                self.assertIsNotNone(evidence)
                self.assertFalse(evidence["auto_eligible"])
                self.assertIn(blocker, evidence["blockers"])

    def test_non_authoritative_chunk_or_chapter_prefix_is_rejected(self):
        text = "鲁卫英，道号璇玑子。"
        with self.assertRaises(er.AuthoritativeTextMismatch):
            er.find_strict_identity_evidence(
                text,
                text_revision=3,
                chunk_start=0,
                raw_chunk_text="[当前章节：第七百章]\n" + text,
                left_name="鲁卫英",
                right_name="璇玑子",
            )

    def test_alias_kinds_use_declared_taxonomy(self):
        cases = {
            "鲁卫英，本名鲁大。": "proper_name",
            "鲁卫英，乳名阿英。": "childhood_name",
            "鲁卫英，号守谷居士。": "courtesy_name",
        }
        for text, expected_kind in cases.items():
            with self.subTest(text=text):
                right = text.split("，", 1)[1]
                for marker in ("本名", "乳名", "号"):
                    right = right.replace(marker, "")
                right = right.rstrip("。")
                evidence = er.find_strict_identity_evidence(
                    text,
                    text_revision=1,
                    chunk_start=0,
                    raw_chunk_text=text,
                    left_name="鲁卫英",
                    right_name=right,
                )
                self.assertEqual(evidence["alias_kind"], expected_kind)

    def test_explicit_negation_is_validated_different_from_not_auto(self):
        text = "鲁卫英并非璇玑子。"
        evidence = er.find_strict_identity_evidence(
            text,
            text_revision=9,
            chunk_start=0,
            raw_chunk_text=text,
            left_name="鲁卫英",
            right_name="璇玑子",
        )
        self.assertIsNotNone(evidence)
        self.assertFalse(evidence["auto_eligible"])
        self.assertEqual(evidence["assertion_mode"], "different_from")
        self.assertEqual(evidence["pattern_id"], "DIRECT_DIFFERENT_FROM")

    def test_lu_weiying_real_bridge_fixture_is_45_point_pending(self):
        fixture = (
            "这是一名头发灰白的白袍老者。"
            "老夫鲁卫英，添居天极门长老职位。今晚就到此处一聚吧。"
            + "甲" * 12000
            + "旁边的一人，自然就是天极门那位约他而来的白袍老者了。"
            "而这位是在下的生死之交，天极门璇玑子道友。"
        )
        self.assertIsNone(
            er.find_strict_identity_evidence(
                fixture,
                text_revision=1,
                chunk_start=0,
                raw_chunk_text=fixture,
                left_name="鲁卫英",
                right_name="璇玑子",
            )
        )

        scored = er.score_soft_candidate(
            narrative_distance=12000,
            common_neighbor_degrees={"南陇侯": 4, "韩立": 100},
            same_sect=True,
            matching_description=True,
        )
        disposition = er.candidate_disposition(
            scored["score"], auto_reason=None, blockers=[]
        )
        self.assertEqual(scored["score"], 45)
        self.assertIn("rare_common_neighbor:南陇侯", scored["reason_codes"])
        self.assertNotIn("rare_common_neighbor:韩立", scored["reason_codes"])
        self.assertEqual(disposition, "pending")

    def test_narrative_distance_boundary_and_renamed_isomorph_are_deterministic(self):
        at_boundary = er.score_soft_candidate(
            narrative_distance=er.MAX_NARRATIVE_DISTANCE,
            common_neighbor_degrees={"甲": 4},
            same_sect=True,
            matching_description=True,
        )
        over_boundary = er.score_soft_candidate(
            narrative_distance=er.MAX_NARRATIVE_DISTANCE + 1,
            common_neighbor_degrees={"乙": 4},
            same_sect=True,
            matching_description=True,
        )
        renamed_same_graph = er.score_soft_candidate(
            narrative_distance=er.MAX_NARRATIVE_DISTANCE,
            common_neighbor_degrees={"丙": 4},
            same_sect=True,
            matching_description=True,
        )
        self.assertEqual(at_boundary["score"], 45)
        self.assertEqual(over_boundary["score"], 25)
        self.assertEqual(at_boundary["score"], renamed_same_graph["score"])

    def test_soft_top5_and_pair_cap_never_trim_strong_candidates(self):
        soft = [
            {"id": f"s{i}", "score": i, "strong": False} for i in range(205)
        ]
        strong = [
            {"id": f"h{i}", "score": 0, "strong": True} for i in range(7)
        ]
        selected = er.select_candidate_blocks(strong + soft)
        selected_ids = {item["id"] for item in selected}
        self.assertTrue({item["id"] for item in strong}.issubset(selected_ids))
        self.assertEqual(sum(not item["strong"] for item in selected), 5)
        self.assertEqual(
            [item["score"] for item in selected if not item["strong"]],
            [204, 203, 202, 201, 200],
        )


class IdempotentPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        er.init_schema(self.conn)

    def tearDown(self):
        self.conn.close()

    def _set_text(self, text: str, revision: int = 1):
        self.conn.execute(
            "INSERT OR REPLACE INTO project_text (project_id,text,revision,content_hash) "
            "VALUES ('p1',?,?,?)",
            (text, revision, er.text_hash(text)),
        )

    def test_retry_with_changed_local_ids_and_array_order_is_idempotent(self):
        text = "鲁卫英拜会璇玑子。"
        self._set_text(text)
        first = {
            "nodes": [
                {"id": "lu", "label": "鲁卫英", "sect": "天极门", "start": 0, "end": 3},
                {"id": "xuan", "label": "璇玑子", "sect": "天极门", "start": 5, "end": 8},
            ],
            "edges": [
                {"source": "lu", "target": "xuan", "label": "拜会", "start": 0, "end": 8}
            ],
        }
        retry = {
            "nodes": [
                {"id": "renamed_x", "label": "璇玑子", "sect": "天极门", "start": 5, "end": 8},
                {"id": "renamed_l", "label": "鲁卫英", "sect": "天极门", "start": 0, "end": 3},
            ],
            "edges": [
                {"source": "renamed_l", "target": "renamed_x", "label": "拜会", "start": 0, "end": 8}
            ],
        }

        first_result = er.persist_analysis_result(
            self.conn,
            "p1",
            first,
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        retry_result = er.persist_analysis_result(
            self.conn,
            "p1",
            retry,
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )

        self.assertEqual(first_result["inserted_node_occurrences"], 2)
        self.assertEqual(first_result["inserted_edge_occurrences"], 1)
        self.assertEqual(retry_result["inserted_node_occurrences"], 0)
        self.assertEqual(retry_result["inserted_edge_occurrences"], 0)
        counts = tuple(
            self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "nodes",
                "edges",
                "entity_node_observations",
                "entity_edge_observations",
            )
        )
        self.assertEqual(counts, (2, 1, 2, 1))
        self.assertEqual(
            self.conn.execute("SELECT occurrence FROM edges").fetchone()[0], 1
        )
        state = er.get_resolution_state(self.conn, "p1")
        self.assertEqual(state["project_generation"], 1)

    def test_same_label_at_different_literal_spans_remains_distinct_raw_nodes(self):
        text = "白袍老者先行。白袍老者随后出现。"
        self._set_text(text)
        payload = {
            "nodes": [
                {"id": "a", "label": "白袍老者", "start": 0, "end": 4},
                {"id": "b", "label": "白袍老者", "start": 7, "end": 11},
            ],
            "edges": [],
        }

        er.persist_analysis_result(
            self.conn,
            "p1",
            payload,
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )

        rows = self.conn.execute(
            "SELECT raw_node_id, surface, global_start FROM entity_node_observations "
            "ORDER BY global_start"
        ).fetchall()
        self.assertEqual(len({row["raw_node_id"] for row in rows}), 2)
        self.assertEqual([row["global_start"] for row in rows], [0, 7])

    def test_ambiguous_or_unanchored_span_uses_stable_fact_key_and_never_auto(self):
        text = "璇玑子开口，璇玑子又沉默。"
        self._set_text(text)
        payload_a = {"nodes": [{"id": "x1", "label": "璇玑子"}], "edges": []}
        payload_b = {"nodes": [{"id": "changed", "label": "璇玑子"}], "edges": []}

        first = er.persist_analysis_result(
            self.conn,
            "p1",
            payload_a,
            chunk_index=2,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        retry = er.persist_analysis_result(
            self.conn,
            "p1",
            payload_b,
            chunk_index=2,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )

        self.assertEqual(first["inserted_node_occurrences"], 1)
        self.assertEqual(retry["inserted_node_occurrences"], 0)
        row = self.conn.execute(
            "SELECT anchored, global_start, global_end FROM entity_node_observations"
        ).fetchone()
        self.assertEqual(tuple(row), (0, -1, -1))
        self.assertEqual(first["auto_eligible_raw_node_ids"], [])

    def test_supplied_invalid_or_half_missing_span_never_falls_back_to_unique_literal(self):
        text = "鲁卫英与璇玑子同行，南陇侯旁观。"
        self._set_text(text)
        payload = {
            "nodes": [
                {"id": "lu", "label": "鲁卫英", "start": 1, "end": 4},
                {
                    "id": "xuan",
                    "label": "璇玑子",
                    "start": None,
                    "end": text.index("璇玑子") + len("璇玑子"),
                },
                {"id": "nan", "label": "南陇侯"},
            ],
            "edges": [],
        }

        result = er.persist_analysis_result(
            self.conn,
            "p1",
            payload,
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )

        anchored = {
            row["surface"]: row["anchored"]
            for row in self.conn.execute(
                "SELECT surface,anchored FROM entity_node_observations"
            )
        }
        self.assertEqual(anchored, {"鲁卫英": 0, "璇玑子": 0, "南陇侯": 1})
        auto_surfaces = {
            self.conn.execute(
                "SELECT surface FROM entity_node_observations WHERE raw_node_id=?",
                (raw_id,),
            ).fetchone()[0]
            for raw_id in result["auto_eligible_raw_node_ids"]
        }
        self.assertEqual(auto_surfaces, {"南陇侯"})

    def test_prefix_or_stale_revision_cannot_persist_authoritative_offsets(self):
        text = "鲁卫英，道号璇玑子。"
        self._set_text(text, revision=4)
        payload = {
            "nodes": [{"id": "lu", "label": "鲁卫英", "start": 0, "end": 3}],
            "edges": [],
        }
        with self.assertRaises(er.AuthoritativeTextMismatch):
            er.persist_analysis_result(
                self.conn,
                "p1",
                payload,
                chunk_index=0,
                chunk_start=0,
                raw_chunk_text="[当前章节]\n" + text,
                expected_text_revision=4,
            )
        with self.assertRaises(er.TextRevisionConflict):
            er.persist_analysis_result(
                self.conn,
                "p1",
                payload,
                chunk_index=0,
                chunk_start=0,
                raw_chunk_text=text,
                expected_text_revision=3,
            )

    def test_raw_relationship_direction_is_preserved(self):
        text = "甲帮助乙。乙帮助甲。"
        self._set_text(text)
        payload = {
            "nodes": [
                {"id": "a", "label": "甲", "start": 0, "end": 1},
                {"id": "b", "label": "乙", "start": 3, "end": 4},
            ],
            "edges": [
                {"source": "a", "target": "b", "label": "帮助", "start": 0, "end": 4},
                {"source": "b", "target": "a", "label": "帮助", "start": 5, "end": 9},
            ],
        }
        er.persist_analysis_result(
            self.conn,
            "p1",
            payload,
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        pairs = {
            (row["source_raw_node_id"], row["target_raw_node_id"])
            for row in self.conn.execute(
                "SELECT source_raw_node_id,target_raw_node_id FROM entity_edge_observations"
            )
        }
        self.assertEqual(len(pairs), 2)

    def test_unanchored_node_retry_ignores_mutable_sect_and_chapter_metadata(self):
        text = "无人现身。"
        self._set_text(text)
        first = er.persist_analysis_result(
            self.conn,
            "p1",
            {
                "nodes": [
                    {"id": "x", "label": "神秘人", "sect": "甲门", "chapter": "一"}
                ],
                "edges": [],
            },
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        retry = er.persist_analysis_result(
            self.conn,
            "p1",
            {
                "nodes": [
                    {"id": "renamed", "label": "神秘人", "sect": "乙门", "chapter": "二"}
                ],
                "edges": [],
            },
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        self.assertEqual(first["inserted_node_occurrences"], 1)
        self.assertEqual(retry["inserted_node_occurrences"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM entity_node_observations").fetchone()[0],
            1,
        )

    def test_persist_validates_authoritative_text_inside_the_write_transaction(self):
        text = "\u7532"
        self._set_text(text)
        original = er._load_authoritative_text
        transaction_states = []

        def checked(conn, project_id):
            transaction_states.append(conn.in_transaction)
            return original(conn, project_id)

        er._load_authoritative_text = checked
        try:
            er.persist_analysis_result(
                self.conn,
                "p1",
                {"nodes": [{"id": "a", "label": text, "start": 0, "end": 1}], "edges": []},
                chunk_index=0,
                chunk_start=0,
                raw_chunk_text=text,
                expected_text_revision=1,
            )
        finally:
            er._load_authoritative_text = original
        self.assertEqual(transaction_states, [True])

    def test_unanchored_edge_key_preserves_chapter_stage_and_fact(self):
        text = "甲与乙相遇。"
        self._set_text(text)
        base_nodes = [
            {"id": "a", "label": "甲", "start": 0, "end": 1},
            {"id": "b", "label": "乙", "start": 2, "end": 3},
        ]
        for chapter, stage in (("一", "初遇"), ("二", "反目")):
            er.persist_analysis_result(
                self.conn,
                "p1",
                {
                    "nodes": base_nodes,
                    "edges": [
                        {
                            "source": "a",
                            "target": "b",
                            "label": "关系变化",
                            "chapter": chapter,
                            "stage": stage,
                        }
                    ],
                },
                chunk_index=0,
                chunk_start=0,
                raw_chunk_text=text,
                expected_text_revision=1,
            )
        rows = self.conn.execute(
            "SELECT chapter,stage,anchored FROM entity_edge_observations ORDER BY chapter"
        ).fetchall()
        self.assertEqual([tuple(row) for row in rows], [("一", "初遇", 0), ("二", "反目", 0)])

    def test_duplicate_response_local_node_id_is_rejected(self):
        text = "甲与乙相遇。"
        self._set_text(text)
        with self.assertRaises(ValueError):
            er.persist_analysis_result(
                self.conn,
                "p1",
                {
                    "nodes": [
                        {"id": "same", "label": "甲", "start": 0, "end": 1},
                        {"id": "same", "label": "乙", "start": 2, "end": 3},
                    ],
                    "edges": [],
                },
                chunk_index=0,
                chunk_start=0,
                raw_chunk_text=text,
                expected_text_revision=1,
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 0)

    def test_edge_span_must_cover_both_validated_endpoint_spans(self):
        text = "甲帮助乙。"
        self._set_text(text)
        er.persist_analysis_result(
            self.conn,
            "p1",
            {
                "nodes": [
                    {"id": "a", "label": "甲", "start": 0, "end": 1},
                    {"id": "b", "label": "乙", "start": 3, "end": 4},
                ],
                "edges": [
                    {
                        "source": "a",
                        "target": "b",
                        "label": "帮助",
                        "start": 0,
                        "end": 1,
                    }
                ],
            },
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        edge = self.conn.execute(
            "SELECT anchored,global_start,global_end FROM entity_edge_observations"
        ).fetchone()
        self.assertEqual(tuple(edge), (0, -1, -1))


class ScanGenerationTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        er.init_schema(self.conn)
        text = "鲁卫英来到天极门。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )

    def tearDown(self):
        self.conn.close()

    def test_scan_lock_uses_owner_token_and_unexpired_lease(self):
        scan = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=30,
            now_epoch=100,
        )
        self.assertEqual((scan["generation"], scan["status"]), (1, "running"))

        with self.assertRaises(er.ScanLocked):
            er.start_resolution_scan(
                self.conn,
                "p1",
                owner_token="owner-b",
                expected_version=0,
                expected_project_generation=0,
                text_revision=1,
                resolver_version="resolver-1",
                lease_seconds=30,
                now_epoch=120,
            )

    def test_same_owner_retry_does_not_replace_an_unexpired_scan(self):
        first = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=30,
            now_epoch=100,
        )
        retry = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=30,
            now_epoch=110,
        )
        self.assertEqual(retry["generation"], first["generation"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_resolution_scans WHERE project_id='p1'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM entity_resolution_scans WHERE project_id='p1'"
            ).fetchone()[0],
            "running",
        )

    def test_expired_lease_can_be_reclaimed_and_old_owner_cannot_apply(self):
        first = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=10,
            now_epoch=100,
        )
        second = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-b",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=10,
            now_epoch=111,
        )
        self.assertEqual(second["generation"], first["generation"] + 1)
        with self.assertRaises(er.ScanCASConflict):
            er.finish_resolution_scan(
                self.conn,
                "p1",
                generation=first["generation"],
                owner_token="owner-a",
                expected_project_generation=0,
                text_revision=1,
                status="completed",
            )

    def test_raw_write_after_scan_start_invalidates_scan_apply(self):
        scan = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=30,
            now_epoch=100,
        )
        text = "鲁卫英来到天极门。"
        er.persist_analysis_result(
            self.conn,
            "p1",
            {"nodes": [{"id": "x", "label": "鲁卫英", "start": 0, "end": 3}], "edges": []},
            chunk_index=0,
            chunk_start=0,
            raw_chunk_text=text,
            expected_text_revision=1,
        )
        with self.assertRaises(er.ScanCASConflict):
            er.finish_resolution_scan(
                self.conn,
                "p1",
                generation=scan["generation"],
                owner_token="owner-a",
                expected_project_generation=0,
                text_revision=1,
                status="completed",
            )

    def test_text_replacement_bumps_revision_generation_and_version_atomically(self):
        updated = er.replace_authoritative_text(
            self.conn,
            "p1",
            "鲁卫英离开天极门。",
            expected_text_revision=1,
            expected_version=0,
        )
        self.assertEqual(updated["text_revision"], 2)
        self.assertEqual(updated["project_generation"], 1)
        self.assertEqual(updated["version"], 1)
        row = self.conn.execute(
            "SELECT text,revision,content_hash FROM project_text WHERE project_id='p1'"
        ).fetchone()
        self.assertEqual(row["revision"], 2)
        self.assertEqual(row["content_hash"], er.text_hash(row["text"]))

    def test_failed_scan_records_independent_status_without_touching_raw_rows(self):
        scan = er.start_resolution_scan(
            self.conn,
            "p1",
            owner_token="owner-a",
            expected_version=0,
            expected_project_generation=0,
            text_revision=1,
            resolver_version="resolver-1",
            lease_seconds=30,
            now_epoch=100,
        )
        er.finish_resolution_scan(
            self.conn,
            "p1",
            generation=scan["generation"],
            owner_token="owner-a",
            expected_project_generation=0,
            text_revision=1,
            status="failed",
            error="scanner crashed",
        )
        state = er.get_resolution_state(self.conn, "p1")
        self.assertEqual(state["scan_status"], "failed")
        self.assertEqual(state["scan_error"], "scanner crashed")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 0
        )


class ResolvedProjectionTests(unittest.TestCase):
    def test_mapping_collapses_only_read_view_and_hides_identity_self_loop(self):
        nodes = [
            {"id": "lu", "label": "鲁卫英", "sect": "天极门", "chapter": "718"},
            {"id": "xuan", "label": "璇玑子", "sect": "天极门", "chapter": "722"},
            {"id": "nan", "label": "南陇侯", "sect": "", "chapter": "722"},
        ]
        edges = [
            {"id": "e1", "source": "xuan", "target": "lu", "label": "同一人物证据", "chapter": "722", "stage": "介绍", "occurrence": 1},
            {"id": "e2", "source": "xuan", "target": "nan", "label": "生死之交", "chapter": "722", "stage": "介绍", "occurrence": 1},
        ]
        original_nodes = copy.deepcopy(nodes)
        original_edges = copy.deepcopy(edges)
        mappings = [
            {"source_node_id": "xuan", "canonical_node_id": "lu", "active": 1, "mapping_kind": "manual_identity"}
        ]

        result = er.build_resolved_graph(nodes, edges, mappings=mappings)

        self.assertEqual(nodes, original_nodes)
        self.assertEqual(edges, original_edges)
        self.assertEqual(result["canonicalNodeMap"]["xuan"], "lu")
        self.assertEqual({node["id"] for node in result["nodes"]}, {"lu", "nan"})
        self.assertEqual(len(result["edges"]), 1)
        self.assertEqual(
            (result["edges"][0]["source"], result["edges"][0]["target"]),
            ("lu", "nan"),
        )

    def test_relationship_projection_preserves_direction_chapter_stage_and_timeline(self):
        nodes = [{"id": "a", "label": "甲"}, {"id": "b", "label": "乙"}]
        edges = [
            {"id": "e1", "source": "a", "target": "b", "label": "帮助", "chapter": "1", "stage": "初遇", "occurrence": 1},
            {"id": "e2", "source": "a", "target": "b", "label": "帮助", "chapter": "1", "stage": "初遇", "occurrence": 2},
            {"id": "e3", "source": "b", "target": "a", "label": "帮助", "chapter": "1", "stage": "初遇", "occurrence": 1},
            {"id": "e4", "source": "a", "target": "b", "label": "帮助", "chapter": "2", "stage": "重逢", "occurrence": 1},
        ]

        result = er.build_resolved_graph(nodes, edges, mappings=[])

        facts = {
            (edge["source"], edge["target"], edge["chapter"], edge["stage"]): edge
            for edge in result["edges"]
        }
        self.assertEqual(len(facts), 3)
        self.assertEqual(facts[("a", "b", "1", "初遇")]["occurrence"], 3)
        self.assertEqual(facts[("b", "a", "1", "初遇")]["occurrence"], 1)
        self.assertEqual(facts[("a", "b", "2", "重逢")]["occurrence"], 1)
        self.assertEqual(len(result["timeline"]), 3)

    def test_projection_preserves_edge_chapter_order_for_preview(self):
        # The graph "preview" scope shows the first N distinct chapters in edge
        # order. Sorted merged keys used to reorder edges, so preview showed
        # arbitrary chapters instead of the opening ones.
        nodes = [
            {"id": "a", "label": "甲"},
            {"id": "b", "label": "乙"},
            {"id": "c", "label": "丙"},
            {"id": "d", "label": "丁"},
        ]
        edges = [
            {"id": "e1", "source": "a", "target": "b", "label": "帮助", "chapter": "第一章", "occurrence": 1},
            {"id": "e2", "source": "c", "target": "d", "label": "帮助", "chapter": "第二章", "occurrence": 1},
            {"id": "e3", "source": "a", "target": "c", "label": "帮助", "chapter": "第三章", "occurrence": 1},
            {"id": "e4", "source": "b", "target": "d", "label": "帮助", "chapter": "第四章", "occurrence": 1},
        ]
        result = er.build_resolved_graph(nodes, edges, mappings=[])
        chapters = [edge["chapter"] for edge in result["edges"]]
        self.assertEqual(
            chapters,
            ["第一章", "第二章", "第三章", "第四章"],
        )
        self.assertEqual([edge["chapter"] for edge in result["timeline"]], chapters)

    def test_mapping_chain_root_is_independent_of_row_order(self):
        nodes = [
            {"id": "a", "label": "甲"},
            {"id": "b", "label": "乙"},
            {"id": "c", "label": "丙"},
        ]
        forward = [
            {"source_node_id": "a", "canonical_node_id": "b", "active": 1, "mapping_kind": "manual_identity"},
            {"source_node_id": "b", "canonical_node_id": "c", "active": 1, "mapping_kind": "manual_identity"},
        ]
        reverse_order = list(reversed(forward))
        one = er.build_resolved_graph(nodes, [], mappings=forward)
        two = er.build_resolved_graph(nodes, [], mappings=reverse_order)
        self.assertEqual(one["canonicalNodeMap"], two["canonicalNodeMap"])
        self.assertEqual(one["canonicalNodeMap"], {"a": "c", "b": "c", "c": "c"})

    def test_provisional_group_never_enters_canonical_identity_map(self):
        nodes = [
            {"id": "elder_1", "label": "白袍老者"},
            {"id": "elder_2", "label": "白袍老者"},
        ]
        provisional_names = [
            {"id": "prov_white", "display_name": "白袍老者", "active": 1}
        ]
        memberships = [
            {"provisional_name_id": "prov_white", "raw_node_id": "elder_1", "active": 1},
            {"provisional_name_id": "prov_white", "raw_node_id": "elder_2", "active": 1},
        ]

        edges = [
            {
                "id": "e1",
                "source": "elder_1",
                "target": "visitor",
                "label": "会面",
                "chapter": "1",
            },
            {
                "id": "e2",
                "source": "elder_2",
                "target": "visitor",
                "label": "会面",
                "chapter": "2",
            },
        ]
        nodes.append({"id": "visitor", "label": "访客"})
        result = er.build_resolved_graph(
            nodes,
            edges,
            mappings=[],
            provisional_names=provisional_names,
            provisional_memberships=memberships,
        )

        self.assertEqual(
            result["canonicalNodeMap"],
            {"elder_1": "elder_1", "elder_2": "elder_2", "visitor": "visitor"},
        )
        self.assertEqual(
            result["provisionalDisplayGroupMap"],
            {"elder_1": "prov_white", "elder_2": "prov_white"},
        )
        provisional_nodes = [
            node for node in result["nodes"] if node["identityStatus"] == "provisional"
        ]
        self.assertEqual(len(provisional_nodes), 1)
        self.assertEqual(provisional_nodes[0]["id"], "prov_white")
        self.assertEqual(
            provisional_nodes[0]["rawNodeIds"], ["elder_1", "elder_2"]
        )
        self.assertEqual(
            {(edge["source"], edge["target"]) for edge in result["edges"]},
            {("prov_white", "visitor")},
        )

    def test_corrupt_mapping_cycle_falls_back_to_raw_ids(self):
        nodes = [{"id": "a", "label": "甲"}, {"id": "b", "label": "乙"}]
        mappings = [
            {"source_node_id": "a", "canonical_node_id": "b", "active": 1, "mapping_kind": "manual_identity"},
            {"source_node_id": "b", "canonical_node_id": "a", "active": 1, "mapping_kind": "manual_identity"},
        ]
        result = er.build_resolved_graph(nodes, [], mappings=mappings)
        self.assertEqual(result["canonicalNodeMap"], {"a": "a", "b": "b"})
        self.assertEqual(set(result["resolutionWarnings"]), {"mapping_cycle:a", "mapping_cycle:b"})


class VersionedDecisionTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        er.init_schema(self.conn)
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1','甲乙丙',1,?)",
            (er.text_hash("甲乙丙"),),
        )
        er.ensure_resolution_state(self.conn, "p1")
        self.conn.execute(
            """UPDATE entity_resolution_state
               SET generation=1,text_revision=1,resolver_version='test-resolver'
               WHERE project_id='p1'"""
        )

    def tearDown(self):
        self.conn.close()

    def _raw(self, raw_id, label, start, name_kind=None, anchored=1):
        self.conn.execute(
            "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?,?,?,?)",
            (raw_id, label, "天极门", "", "p1"),
        )
        key = f"obs_{raw_id}"
        self.conn.execute(
            """INSERT INTO entity_node_observations
               (occurrence_key,project_id,raw_node_id,local_id,surface,surface_norm,
                sect,chapter,name_kind,text_revision,chunk_index,global_start,
                global_end,quote,anchored,normalization_version,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                "p1",
                raw_id,
                "local",
                label,
                er.normalize_alias(label),
                "天极门",
                "",
                name_kind,
                1,
                0,
                start if anchored else -1,
                start + len(label) if anchored else -1,
                label if anchored else "",
                anchored,
                1,
                "t",
            ),
        )

    def _candidate(
        self,
        cid,
        source,
        target,
        *,
        alias="",
        alias_kind=None,
        blockers=None,
        hard=None,
        status="pending",
    ):
        self.conn.execute(
            """INSERT INTO entity_resolution_candidates
               (id,project_id,source_node_id,target_node_id,suggested_canonical_node_id,
                alias,alias_kind,score,status,version,scan_generation,auto_eligible,
                evidence_json,blockers_json,hard_constraints_json,reason_codes_json,
                text_revision,resolver_version,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cid,
                "p1",
                source,
                target,
                target,
                alias,
                alias_kind,
                45,
                status,
                1,
                1,
                0,
                "[]",
                __import__("json").dumps(blockers or [], ensure_ascii=False),
                __import__("json").dumps(hard or [], ensure_ascii=False),
                "[]",
                1,
                "test-resolver",
                "t",
                "t",
            ),
        )

    def test_accept_uses_deterministic_root_and_keeps_raw_rows_unchanged(self):
        self._raw("lu", "鲁卫英", 0, "proper_name")
        self._raw("xuan", "璇玑子", 100, "dao_name")
        self._candidate("c1", "xuan", "lu", alias="璇玑子", alias_kind="dao_name")
        raw_before = {
            "nodes": [dict(row) for row in self.conn.execute("SELECT * FROM nodes ORDER BY id")],
            "edges": [dict(row) for row in self.conn.execute("SELECT * FROM edges ORDER BY id")],
        }

        result = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            register_alias=True,
            alias_kind="dao_name",
            reason="人工复核",
        )

        mapping = self.conn.execute(
            "SELECT source_node_id,canonical_node_id FROM entity_canonical_mappings WHERE active=1"
        ).fetchone()
        self.assertEqual(tuple(mapping), ("xuan", "lu"))
        alias = self.conn.execute(
            "SELECT alias,canonical_node_id,alias_kind FROM entity_aliases WHERE active=1"
        ).fetchone()
        self.assertEqual(tuple(alias), ("璇玑子", "lu", "dao_name"))
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["project_generation"], 1)
        self.assertEqual(
            raw_before,
            {
                "nodes": [dict(row) for row in self.conn.execute("SELECT * FROM nodes ORDER BY id")],
                "edges": [dict(row) for row in self.conn.execute("SELECT * FROM edges ORDER BY id")],
            },
        )
        self.assertEqual(
            er.choose_canonical_root(self.conn, "p1", "xuan", "lu"),
            er.choose_canonical_root(self.conn, "p1", "lu", "xuan"),
        )

    def test_expected_version_and_candidate_version_are_required(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "dao_name")
        self._candidate("c1", "b", "a")
        with self.assertRaises(er.VersionConflict):
            er.decide_candidate(
                self.conn,
                "p1",
                "c1",
                action="accept",
                expected_version=9,
                expected_candidate_version=1,
            )
        with self.assertRaises(er.CandidateVersionConflict):
            er.decide_candidate(
                self.conn,
                "p1",
                "c1",
                action="accept",
                expected_version=0,
                expected_candidate_version=9,
            )

    def test_graph_edge_is_soft_blocker_but_manual_override_can_accept(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "dao_name")
        self._candidate("c1", "b", "a", blockers=["graph_edge_between_nodes"])
        with self.assertRaises(er.SoftBlockerRequiresOverride):
            er.decide_candidate(
                self.conn,
                "p1",
                "c1",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
            )
        accepted = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            override_blockers=True,
            reason="人工确认该边为模型误抽取",
        )
        self.assertEqual(accepted["candidate"]["status"], "accepted")

    def test_alias_conflict_blocks_registration_but_allows_audited_map_only(self):
        self._raw("lu", "鲁卫英", 0, "proper_name")
        self._raw("xuan", "璇玑子", 10, "dao_name")
        self._raw("other", "另一人", 20, "proper_name")
        self._candidate("c1", "xuan", "lu", alias="璇玑子", alias_kind="dao_name")
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_old','p1','璇玑子',?,'other','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )
        with self.assertRaises(er.AliasConflict):
            er.decide_candidate(
                self.conn,
                "p1",
                "c1",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
                register_alias=True,
                alias_kind="dao_name",
            )
        result = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            register_alias=False,
            reason="仅映射当前 occurrence",
        )
        self.assertEqual(result["candidate"]["status"], "accepted")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_resolution_events WHERE action='accept'"
            ).fetchone()[0],
            1,
        )

    def test_cannot_link_is_hard_even_when_override_requested(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "dao_name")
        self._candidate("c1", "b", "a")
        self.conn.execute(
            """INSERT INTO entity_cannot_links
               (id,project_id,left_node_id,right_node_id,reason,active,version,created_at)
               VALUES ('cl1','p1','a','b','validated different_from',1,1,'t')"""
        )
        with self.assertRaises(er.HardConstraintViolation):
            er.decide_candidate(
                self.conn,
                "p1",
                "c1",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
                override_blockers=True,
            )

    def test_reject_can_be_undone_or_reopened_with_cannot_link_deactivated(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "dao_name")
        self._candidate("c1", "b", "a")
        rejected = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="reject",
            expected_version=0,
            expected_candidate_version=1,
            create_cannot_link=True,
            reason="确认不同人物",
        )
        undone = er.undo_resolution(
            self.conn,
            "p1",
            rejected["event_id"],
            expected_version=1,
            reason="复核撤销拒绝",
        )
        self.assertEqual(undone["candidate"]["status"], "pending")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_cannot_links WHERE active=1"
            ).fetchone()[0],
            0,
        )
        rejected_again = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="reject",
            expected_version=2,
            expected_candidate_version=3,
            create_cannot_link=True,
        )
        reopened = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="reopen",
            expected_version=3,
            expected_candidate_version=rejected_again["candidate"]["version"],
        )
        self.assertEqual(reopened["candidate"]["status"], "pending")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_cannot_links WHERE active=1"
            ).fetchone()[0],
            0,
        )

    def test_verified_alias_maps_second_raw_node_then_origin_undo_restores_all(self):
        text = "鲁卫英在此。璇玑子出现。后来璇玑子再次出现。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        first_xuan = text.index("璇玑子")
        second_xuan = text.index("璇玑子", first_xuan + 1)
        self._raw("lu", "鲁卫英", text.index("鲁卫英"), "proper_name")
        self._raw("xuan1", "璇玑子", first_xuan, "dao_name")
        self._candidate("c1", "xuan1", "lu", alias="璇玑子", alias_kind="dao_name")
        accepted = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            register_alias=True,
            alias_kind="dao_name",
        )
        self._raw("xuan2", "璇玑子", second_xuan, "dao_name")
        auto = er.apply_verified_alias(
            self.conn,
            "p1",
            "xuan2",
            expected_version=1,
        )
        self.assertEqual(auto["status"], "accepted")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings WHERE active=1"
            ).fetchone()[0],
            2,
        )

        er.undo_resolution(
            self.conn,
            "p1",
            accepted["event_id"],
            expected_version=2,
            reason="撤销原始别名确认",
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings WHERE active=1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_aliases WHERE active=1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 3)

    def test_verified_alias_with_graph_edge_becomes_pending_after_full_slice_write(self):
        text = "鲁卫英在此。璇玑子出现。后来璇玑子再次出现。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        first_xuan = text.index("璇玑子")
        second_xuan = text.index("璇玑子", first_xuan + 1)
        self._raw("lu", "鲁卫英", text.index("鲁卫英"), "proper_name")
        self._raw("xuan1", "璇玑子", first_xuan, "dao_name")
        self._candidate("c1", "xuan1", "lu", alias="璇玑子", alias_kind="dao_name")
        er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            register_alias=True,
            alias_kind="dao_name",
        )
        self._raw("xuan2", "璇玑子", second_xuan, "dao_name")
        self.conn.execute(
            "INSERT INTO edges (id,source,target,label,project_id) VALUES ('e','xuan2','lu','交谈','p1')"
        )
        result = er.apply_verified_alias(
            self.conn, "p1", "xuan2", expected_version=1
        )
        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings WHERE source_node_id='xuan2' AND active=1"
            ).fetchone()[0],
            0,
        )

    def test_accepting_one_provisional_member_does_not_validate_its_namesake(self):
        self._raw("lu", "鲁卫英", 0, "proper_name")
        self._raw("elder1", "白袍老者", 10, None)
        self._raw("elder2", "白袍老者", 20, None)
        group = er.create_provisional_name(
            self.conn,
            "p1",
            "白袍老者",
            ["elder1", "elder2"],
            expected_version=0,
            reason="同名展示聚类",
        )
        self._candidate("c1", "elder1", "lu")
        accepted = er.decide_candidate(
            self.conn,
            "p1",
            "c1",
            action="accept",
            expected_version=1,
            expected_candidate_version=1,
            register_alias=False,
        )
        active_sources = {
            row[0]
            for row in self.conn.execute(
                "SELECT source_node_id FROM entity_canonical_mappings WHERE active=1"
            )
        }
        self.assertEqual(active_sources, {"elder1"})
        self.assertNotIn("elder2", active_sources)
        listing = er.list_resolutions(self.conn, "p1", status="pending")
        provisional = next(
            item for item in listing["items"] if item["itemType"] == "provisional_group"
        )
        self.assertEqual(provisional["sourceNodeIds"], ["elder2"])
        split = er.deactivate_provisional_membership(
            self.conn,
            "p1",
            group["id"],
            "elder2",
            expected_version=accepted["version"],
            reason="确认两个白袍老者并非同一展示项",
        )
        self.assertEqual(split["version"], accepted["version"] + 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT active FROM entity_provisional_memberships WHERE raw_node_id='elder2'"
            ).fetchone()[0],
            0,
        )

    def test_batch_provisional_split_bumps_once_and_is_undoable(self):
        for offset, raw_id, label in ((0, "a", "甲"), (1, "b", "乙"), (2, "c", "丙")):
            self._raw(raw_id, label, offset)
        group = er.create_provisional_name(
            self.conn,
            "p1",
            "临时同名",
            ["a", "b", "c"],
            expected_version=0,
        )

        split = er.deactivate_provisional_memberships(
            self.conn,
            "p1",
            group["id"],
            ["b", "a", "b"],
            expected_version=1,
            reason="人工拆分两个 occurrence",
        )

        self.assertEqual(split["version"], 2)
        self.assertEqual(split["source_node_ids"], ["a", "b"])
        active = {
            row["raw_node_id"]: row["active"]
            for row in self.conn.execute(
                "SELECT raw_node_id,active FROM entity_provisional_memberships"
            )
        }
        self.assertEqual(active, {"a": 0, "b": 0, "c": 1})
        event = self.conn.execute(
            "SELECT before_json,after_json FROM entity_resolution_events WHERE id=?",
            (split["event_id"],),
        ).fetchone()
        before = __import__("json").loads(event["before_json"])
        after = __import__("json").loads(event["after_json"])
        self.assertEqual(len(before["memberships"]), 2)
        self.assertEqual(len(after["memberships"]), 2)

        undone = er.undo_resolution(
            self.conn,
            "p1",
            split["event_id"],
            expected_version=2,
            reason="撤销批量拆分",
        )
        self.assertEqual(undone["version"], 3)
        self.assertTrue(
            all(
                row["active"] == 1
                for row in self.conn.execute(
                    "SELECT active FROM entity_provisional_memberships"
                )
            )
        )

    def test_batch_provisional_split_missing_member_rolls_back_everything(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        group = er.create_provisional_name(
            self.conn, "p1", "临时同名", ["a", "b"], expected_version=0
        )

        with self.assertRaises(er.DecisionStateConflict):
            er.deactivate_provisional_memberships(
                self.conn,
                "p1",
                group["id"],
                ["a", "missing"],
                expected_version=1,
            )

        self.assertEqual(er.get_resolution_state(self.conn, "p1")["version"], 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships WHERE active=1"
            ).fetchone()[0],
            2,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_resolution_events WHERE action='provisional_split'"
            ).fetchone()[0],
            0,
        )

    def test_provisional_split_undo_rejects_membership_changed_after_event(self):
        self._raw("a", "甲", 0)
        group = er.create_provisional_name(
            self.conn, "p1", "临时同名", ["a"], expected_version=0
        )
        split = er.deactivate_provisional_memberships(
            self.conn,
            "p1",
            group["id"],
            ["a"],
            expected_version=1,
        )
        self.conn.execute(
            "UPDATE entity_provisional_memberships SET version=version+1 WHERE raw_node_id='a'"
        )

        with self.assertRaises(er.VersionConflict):
            er.undo_resolution(
                self.conn,
                "p1",
                split["event_id"],
                expected_version=2,
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT active FROM entity_provisional_memberships WHERE raw_node_id='a'"
            ).fetchone()[0],
            0,
        )


    def test_cannot_link_is_lifted_across_current_canonical_components(self):
        for offset, raw_id in enumerate(("a", "b", "c", "d")):
            self._raw(raw_id, raw_id.upper(), offset)
        self.conn.execute(
            """INSERT INTO entity_canonical_mappings
               (id,project_id,source_node_id,canonical_node_id,resolution_id,
                mapping_kind,active,version,created_at)
               VALUES ('m_ac','p1','a','c','old_ac','manual_identity',1,1,'t')"""
        )
        self.conn.execute(
            """INSERT INTO entity_canonical_mappings
               (id,project_id,source_node_id,canonical_node_id,resolution_id,
                mapping_kind,active,version,created_at)
               VALUES ('m_bd','p1','b','d','old_bd','manual_identity',1,1,'t')"""
        )
        self.conn.execute(
            """INSERT INTO entity_cannot_links
               (id,project_id,left_node_id,right_node_id,reason,active,version,created_at)
               VALUES ('cl_ab','p1','a','b','validated different_from',1,1,'t')"""
        )
        self._candidate("c_component", "c", "d")

        with self.assertRaises(er.HardConstraintViolation):
            er.decide_candidate(
                self.conn,
                "p1",
                "c_component",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
                override_blockers=True,
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings WHERE active=1"
            ).fetchone()[0],
            2,
        )

    def test_manual_accept_can_choose_either_candidate_component_but_not_a_third(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "dao_name")
        self._raw("third", "丙", 2, "proper_name")
        self._candidate("c_choose", "b", "a")

        chosen = er.decide_candidate(
            self.conn,
            "p1",
            "c_choose",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
            canonical_node_id="b",
        )
        mapping = self.conn.execute(
            "SELECT source_node_id,canonical_node_id FROM entity_canonical_mappings WHERE active=1"
        ).fetchone()
        self.assertEqual(tuple(mapping), ("a", "b"))
        self.assertEqual(chosen["candidate"]["status"], "accepted")

    def test_manual_accept_rejects_canonical_node_outside_both_components(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        self._raw("third", "丙", 2)
        self._candidate("c_illegal", "a", "b")
        with self.assertRaises(er.HardConstraintViolation):
            er.decide_candidate(
                self.conn,
                "p1",
                "c_illegal",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
                canonical_node_id="third",
            )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM entity_canonical_mappings").fetchone()[0],
            0,
        )

    def test_unstable_alias_kind_cannot_be_registered(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        self._candidate("c_alias_kind", "b", "a", alias="小乙", alias_kind="nickname")
        with self.assertRaises(ValueError):
            er.decide_candidate(
                self.conn,
                "p1",
                "c_alias_kind",
                action="accept",
                expected_version=0,
                expected_candidate_version=1,
                register_alias=True,
                alias_kind="nickname",
            )

    def test_verified_alias_graph_blocker_is_lifted_across_target_component(self):
        text = "璇玑子出现。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        self._raw("canonical", "鲁卫英", 20, "proper_name")
        self._raw("member", "白袍老者", 30)
        self._raw("source", "璇玑子", text.index("璇玑子"), "dao_name")
        self.conn.execute(
            """INSERT INTO entity_canonical_mappings
               (id,project_id,source_node_id,canonical_node_id,resolution_id,
                mapping_kind,active,version,created_at)
               VALUES ('m_member','p1','member','canonical','old','manual_identity',1,1,'t')"""
        )
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_x','p1','璇玑子',?,'canonical','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )
        self.conn.execute(
            "INSERT INTO edges (id,source,target,label,project_id) VALUES ('e','source','member','交谈','p1')"
        )

        result = er.apply_verified_alias(self.conn, "p1", "source", expected_version=0)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings WHERE source_node_id='source' AND active=1"
            ).fetchone()[0],
            0,
        )

    def test_verified_alias_explicit_different_from_in_current_clause_is_hard_blocked(self):
        text = "璇玑子并非鲁卫英。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        self._raw("source", "璇玑子", text.index("璇玑子"), "dao_name")
        self._raw("canonical", "鲁卫英", text.index("鲁卫英"), "proper_name")
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_x','p1','璇玑子',?,'canonical','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )

        result = er.apply_verified_alias(self.conn, "p1", "source", expected_version=0)
        self.assertEqual(result["status"], "pending")
        candidate = self.conn.execute(
            "SELECT hard_constraints_json FROM entity_resolution_candidates WHERE id=?",
            (result["candidate_id"],),
        ).fetchone()
        self.assertIn(
            "validated_different_from",
            __import__("json").loads(candidate["hard_constraints_json"]),
        )
        self.assertEqual(result["mapping_id"], None)

    def test_verified_alias_requires_context_unique_surface_not_per_raw_uniqueness(self):
        text = "璇玑子看向璇玑子。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        first = text.index("璇玑子")
        second = text.index("璇玑子", first + 1)
        self._raw("source1", "璇玑子", first, "dao_name")
        self._raw("source2", "璇玑子", second, "dao_name")
        self._raw("canonical", "鲁卫英", 40, "proper_name")
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_x','p1','璇玑子',?,'canonical','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )

        first_result = er.apply_verified_alias(
            self.conn, "p1", "source1", expected_version=0
        )
        self.assertEqual(first_result["status"], "pending")
        self.assertEqual(first_result["mapping_id"], None)

    def test_verified_alias_retry_is_fully_idempotent(self):
        text = "璇玑子出现。"
        self.conn.execute(
            "UPDATE project_text SET text=?,content_hash=? WHERE project_id='p1'",
            (text, er.text_hash(text)),
        )
        self._raw("source", "璇玑子", text.index("璇玑子"), "dao_name")
        self._raw("canonical", "鲁卫英", 20, "proper_name")
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_x','p1','璇玑子',?,'canonical','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )
        first = er.apply_verified_alias(self.conn, "p1", "source", expected_version=0)
        state_before = er.get_resolution_state(self.conn, "p1")
        counts_before = tuple(
            self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "entity_resolution_candidates",
                "entity_canonical_mappings",
                "entity_resolution_events",
            )
        )

        retry = er.apply_verified_alias(
            self.conn,
            "p1",
            "source",
            expected_version=state_before["version"],
        )

        self.assertEqual(retry["candidate_id"], first["candidate_id"])
        self.assertEqual(retry["event_id"], first["event_id"])
        self.assertEqual(er.get_resolution_state(self.conn, "p1"), state_before)
        self.assertEqual(
            tuple(
                self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in (
                    "entity_resolution_candidates",
                    "entity_canonical_mappings",
                    "entity_resolution_events",
                )
            ),
            counts_before,
        )

    def test_verified_alias_never_overwrites_a_conflicting_active_mapping(self):
        self._raw("a", "甲", 0, "proper_name")
        self._raw("b", "乙", 1, "proper_name")
        self._raw("c", "丙", 2, "proper_name")
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('alias_b','p1','乙',?,'a','proper_name','manual',1,1,'t')""",
            (er.normalize_alias("乙"),),
        )
        self.conn.execute(
            """INSERT INTO entity_canonical_mappings
               (id,project_id,source_node_id,canonical_node_id,resolution_id,mapping_kind,
                active,version,created_at)
               VALUES ('old_map','p1','b','c','old_resolution','manual_identity',1,1,'t')"""
        )

        result = er.apply_verified_alias(self.conn, "p1", "b", expected_version=0)

        self.assertEqual(result["status"], "pending")
        candidate = self.conn.execute(
            "SELECT hard_constraints_json FROM entity_resolution_candidates WHERE id=?",
            (result["candidate_id"],),
        ).fetchone()
        self.assertIn(
            "conflicting_active_mapping",
            __import__("json").loads(candidate["hard_constraints_json"]),
        )
        active = self.conn.execute(
            "SELECT canonical_node_id FROM entity_canonical_mappings "
            "WHERE source_node_id='b' AND active=1"
        ).fetchall()
        self.assertEqual([row[0] for row in active], ["c"])

    def test_text_revision_change_makes_pending_candidate_unacceptable(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        self._candidate("c_stale", "a", "b")
        er.replace_authoritative_text(
            self.conn,
            "p1",
            "甲乙丙丁",
            expected_text_revision=1,
            expected_version=0,
        )
        with self.assertRaises(er.CandidateVersionConflict):
            er.decide_candidate(
                self.conn,
                "p1",
                "c_stale",
                action="accept",
                expected_version=1,
                expected_candidate_version=1,
            )

    def test_old_reject_event_cannot_be_undone_after_candidate_was_reopened(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        self._candidate("c_reject_cas", "a", "b")
        rejected = er.decide_candidate(
            self.conn,
            "p1",
            "c_reject_cas",
            action="reject",
            expected_version=0,
            expected_candidate_version=1,
            create_cannot_link=True,
        )
        reopened = er.decide_candidate(
            self.conn,
            "p1",
            "c_reject_cas",
            action="reopen",
            expected_version=1,
            expected_candidate_version=rejected["candidate"]["version"],
        )
        with self.assertRaises(er.VersionConflict):
            er.undo_resolution(
                self.conn,
                "p1",
                rejected["event_id"],
                expected_version=reopened["version"],
            )

    def test_accept_undo_requires_the_exact_event_after_candidate_snapshot(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        self._candidate("c_accept_cas", "a", "b")
        accepted = er.decide_candidate(
            self.conn,
            "p1",
            "c_accept_cas",
            action="accept",
            expected_version=0,
            expected_candidate_version=1,
        )
        self.conn.execute(
            "UPDATE entity_resolution_candidates SET version=version+1 "
            "WHERE id='c_accept_cas'"
        )

        with self.assertRaises(er.VersionConflict):
            er.undo_resolution(
                self.conn,
                "p1",
                accepted["event_id"],
                expected_version=accepted["version"],
            )

    def test_splitting_all_members_deactivates_ownership_and_undo_restores_both(self):
        self._raw("a", "甲", 0)
        self._raw("b", "乙", 1)
        group = er.create_provisional_name(
            self.conn, "p1", "临时同名", ["a", "b"], expected_version=0
        )
        split = er.deactivate_provisional_memberships(
            self.conn,
            "p1",
            group["id"],
            ["a", "b"],
            expected_version=1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT active FROM entity_provisional_names WHERE id=?", (group["id"],)
            ).fetchone()[0],
            0,
        )
        undone = er.undo_resolution(
            self.conn,
            "p1",
            split["event_id"],
            expected_version=split["version"],
        )
        self.assertEqual(undone["version"], split["version"] + 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT active FROM entity_provisional_names WHERE id=?", (group["id"],)
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships WHERE active=1"
            ).fetchone()[0],
            2,
        )


class LegacyBackfillTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        er.init_schema(self.conn)
        self.text = "张[三]见李四。张[三]再次出现。李四离开。王五旁观。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (self.text, er.text_hash(self.text)),
        )
        er.ensure_resolution_state(self.conn, "p1")
        for raw_id, label in (("zhang", "张[三]"), ("li", "李四"), ("wang", "王五")):
            self.conn.execute(
                "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?, '', '', 'p1')",
                (raw_id, label),
            )

    def tearDown(self):
        self.conn.close()

    def test_backfill_escapes_literals_is_bounded_and_idempotent(self):
        first = er.backfill_legacy_mentions(
            self.conn,
            "p1",
            max_patterns=2,
            max_hits_per_surface=1,
        )
        self.assertEqual(first["patterns_scanned"], 2)
        self.assertTrue(first["truncated"])
        self.assertEqual(first["inserted_occurrences"], 2)
        observations = [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM entity_node_observations ORDER BY global_start"
            )
        ]
        self.assertIn("张[三]", {row["surface"] for row in observations})
        for row in observations:
            self.assertEqual(
                self.text[row["global_start"] : row["global_end"]], row["quote"]
            )
            self.assertEqual(row["anchored"], 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings"
            ).fetchone()[0],
            0,
        )

        retry = er.backfill_legacy_mentions(
            self.conn,
            "p1",
            max_patterns=2,
            max_hits_per_surface=1,
        )
        self.assertEqual(retry["inserted_occurrences"], 0)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_node_observations"
            ).fetchone()[0],
            2,
        )

    def test_ambiguous_legacy_label_owners_are_not_backfilled_or_auto_mapped(self):
        self.conn.execute(
            "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES ('zhang2','张[三]','','','p1')"
        )
        result = er.backfill_legacy_mentions(self.conn, "p1")
        self.assertIn("张[三]", result["ambiguous_surfaces"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_node_observations WHERE surface='张[三]'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM entity_aliases").fetchone()[0],
            0,
        )


class ScanAndListServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "resolution.db")
        self.conn = make_db(self.path)
        er.init_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _factory(self):
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _insert_observation(self, raw_id, label, position, *, sect="天极门", kind=None):
        self.conn.execute(
            "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?,?,?, 'p1')",
            (raw_id, label, sect, ""),
        )
        key = er.stable_node_occurrence_key(
            "p1", 1, position, position + len(label), er.normalize_alias(label)
        )
        self.conn.execute(
            """INSERT INTO entity_node_observations
               (occurrence_key,project_id,raw_node_id,local_id,surface,surface_norm,
                sect,chapter,name_kind,text_revision,chunk_index,global_start,
                global_end,quote,anchored,normalization_version,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                "p1",
                raw_id,
                "legacy",
                label,
                er.normalize_alias(label),
                sect,
                "",
                kind,
                1,
                0,
                position,
                position + len(label),
                label,
                1,
                1,
                "t",
            ),
        )

    def _insert_pending_candidate(self, cid, source, target, *, generation, revision=1, resolver="entity-resolution-v1"):
        self.conn.execute(
            """INSERT INTO entity_resolution_candidates
               (id,project_id,source_node_id,target_node_id,suggested_canonical_node_id,
                alias,score,status,version,scan_generation,auto_eligible,
                evidence_json,blockers_json,hard_constraints_json,reason_codes_json,
                text_revision,resolver_version,created_at,updated_at)
               VALUES (?,?,?,?,?,'',45,'pending',1,?,0,'[]','[]','[]','[]',?,?, 't','t')""",
            (cid, "p1", source, target, target, generation, revision, resolver),
        )

    def test_scan_builds_real_bridge_as_pending_45_and_list_payload(self):
        left = "白袍老者鲁卫英自报姓名。"
        right = "白袍老者后来被介绍为璇玑子。"
        text = left + ("山" * 12_000) + right
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        lu_at = text.index("鲁卫英")
        xuan_at = text.index("璇玑子")
        self._insert_observation("lu", "鲁卫英", lu_at, kind="proper_name")
        self._insert_observation("xuan", "璇玑子", xuan_at, kind="dao_name")
        for raw_id, label in (("nan", "南陇侯"), ("han", "韩立")):
            self.conn.execute(
                "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?, '', '', 'p1')",
                (raw_id, label),
            )
        for edge_id, source, target in (
            ("e_lu_nan", "lu", "nan"),
            ("e_xuan_nan", "xuan", "nan"),
            ("e_lu_han", "lu", "han"),
            ("e_xuan_han", "xuan", "han"),
        ):
            self.conn.execute(
                "INSERT INTO edges (id,source,target,label,project_id) VALUES (?,?,?,'交集','p1')",
                (edge_id, source, target),
            )
        for index in range(51):
            raw_id = f"hub_{index}"
            self.conn.execute(
                "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES (?,?, '', '', 'p1')",
                (raw_id, raw_id),
            )
            self.conn.execute(
                "INSERT INTO edges (id,source,target,label,project_id) VALUES (?,?,?,'认识','p1')",
                (f"e_hub_{index}", "han", raw_id),
            )

        result = er.scan_project(self._factory, "p1", owner_token="scan-owner")
        self.assertEqual(result["status"], "completed")
        row = self.conn.execute(
            "SELECT * FROM entity_resolution_candidates WHERE project_id='p1'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["score"], 45)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["auto_eligible"], 0)
        reasons = __import__("json").loads(row["reason_codes_json"])
        self.assertIn("bounded_narrative_continuity", reasons)
        self.assertIn("rare_common_neighbor:nan", reasons)
        self.assertIn("same_sect", reasons)
        self.assertIn("matching_description", reasons)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings"
            ).fetchone()[0],
            0,
        )

        listing = er.list_resolutions(self.conn, "p1", status="pending")
        self.assertEqual(listing["summary"]["pending"], 1)
        self.assertEqual(listing["scan"]["status"], "completed")
        self.assertEqual(listing["items"][0]["candidateVersion"], 1)
        self.assertEqual(listing["items"][0]["sourceNode"]["label"], "璇玑子")
        self.assertEqual(listing["items"][0]["targetNode"]["label"], "鲁卫英")

    def test_scan_creates_display_only_same_label_provisional_group(self):
        text = "白袍老者出现。白袍老者再次出现。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        first = text.index("白袍老者")
        second = text.index("白袍老者", first + 1)
        self._insert_observation("elder1", "白袍老者", first)
        self._insert_observation("elder2", "白袍老者", second)

        er.scan_project(self._factory, "p1", owner_token="same-label-owner")

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_names WHERE active=1"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships WHERE active=1"
            ).fetchone()[0],
            2,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_aliases"
            ).fetchone()[0],
            0,
        )
        event = self.conn.execute(
            """SELECT before_json,after_json,resulting_version
               FROM entity_resolution_events
               WHERE project_id='p1' AND action='scan_provisional_sync'"""
        ).fetchone()
        self.assertIsNotNone(event)
        self.assertIn("members", __import__("json").loads(event["after_json"]))

        listing = er.list_resolutions(self.conn, "p1", status="pending")
        self.assertEqual(listing["summary"]["pending"], len(listing["items"]))
        self.assertEqual(len(listing["items"]), 1)
        provisional = listing["items"][0]
        self.assertEqual(provisional["itemType"], "provisional_group")
        self.assertEqual(provisional["identityStatus"], "provisional")
        self.assertEqual(provisional["status"], "pending")
        self.assertEqual(provisional["provisionalGroupId"], provisional["id"])
        self.assertEqual(provisional["expectedVersion"], listing["version"])
        self.assertEqual(
            provisional["sourceNodeIds"], ["elder1", "elder2"]
        )
        self.assertEqual(
            [member["id"] for member in provisional["members"]],
            ["elder1", "elder2"],
        )
        self.assertEqual(
            provisional["provisionalRawNodeIds"], ["elder1", "elder2"]
        )
        self.assertEqual(
            provisional["provisionalRawMembers"], provisional["members"]
        )
        self.assertEqual(
            set(provisional["provisionalRawMembers"][0]),
            {
                "id",
                "label",
                "sect",
                "chapter",
                "membershipId",
                "membershipVersion",
                "identityStatus",
            },
        )

    def test_scan_auto_accepts_strict_direct_identity_through_versioned_service(self):
        text = "鲁卫英，道号璇玑子。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation(
            "lu", "鲁卫英", text.index("鲁卫英"), kind="proper_name"
        )
        self._insert_observation(
            "xuan", "璇玑子", text.index("璇玑子"), kind="dao_name"
        )

        result = er.scan_project(self._factory, "p1", owner_token="direct-owner")

        self.assertEqual(result["status"], "completed")
        candidate = self.conn.execute(
            "SELECT status,auto_eligible FROM entity_resolution_candidates"
        ).fetchone()
        self.assertEqual(tuple(candidate), ("accepted", 1))
        mapping = self.conn.execute(
            """SELECT source_node_id,canonical_node_id,mapping_kind
               FROM entity_canonical_mappings WHERE active=1"""
        ).fetchone()
        self.assertEqual(tuple(mapping), ("xuan", "lu", "explicit_identity_auto"))
        alias = self.conn.execute(
            "SELECT alias,alias_kind,verified_by FROM entity_aliases WHERE active=1"
        ).fetchone()
        self.assertEqual(tuple(alias), ("璇玑子", "dao_name", "direct_text"))
        event = self.conn.execute(
            "SELECT action,actor FROM entity_resolution_events WHERE candidate_id IS NOT NULL"
        ).fetchone()
        self.assertEqual(tuple(event), ("auto_accept", "resolver"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 2)

    def test_direct_identity_graph_edge_soft_blocker_stays_pending(self):
        text = "鲁卫英，道号璇玑子。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation(
            "lu", "鲁卫英", text.index("鲁卫英"), kind="proper_name"
        )
        self._insert_observation(
            "xuan", "璇玑子", text.index("璇玑子"), kind="dao_name"
        )
        self.conn.execute(
            """INSERT INTO edges (id,source,target,label,project_id)
               VALUES ('e1','lu','xuan','交谈','p1')"""
        )

        er.scan_project(self._factory, "p1", owner_token="blocked-direct-owner")

        candidate = self.conn.execute(
            "SELECT status,auto_eligible,blockers_json FROM entity_resolution_candidates"
        ).fetchone()
        self.assertEqual(candidate["status"], "pending")
        self.assertEqual(candidate["auto_eligible"], 0)
        self.assertIn(
            "graph_edge_between_nodes",
            __import__("json").loads(candidate["blockers_json"]),
        )

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_canonical_mappings"
            ).fetchone()[0],
            0,
        )

    def test_alias_conflict_is_visible_in_scanned_candidate_and_blocks_auto(self):
        text = "鲁卫英，道号璇玑子。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation("lu", "鲁卫英", text.index("鲁卫英"), kind="proper_name")
        self._insert_observation("xuan", "璇玑子", text.index("璇玑子"), kind="dao_name")
        self.conn.execute(
            "INSERT INTO nodes (id,label,sect,chapter,project_id) VALUES ('other','另一人','','','p1')"
        )
        self.conn.execute(
            """INSERT INTO entity_aliases
               (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,verified_by,
                active,version,created_at)
               VALUES ('old_alias','p1','璇玑子',?,'other','dao_name','manual',1,1,'t')""",
            (er.normalize_alias("璇玑子"),),
        )

        er.scan_project(self._factory, "p1", owner_token="alias-conflict-owner")
        candidate = self.conn.execute(
            "SELECT status,auto_eligible,blockers_json,reason_codes_json FROM entity_resolution_candidates"
        ).fetchone()
        self.assertEqual((candidate["status"], candidate["auto_eligible"]), ("pending", 0))
        self.assertIn("alias_conflict", __import__("json").loads(candidate["blockers_json"]))
        self.assertIn("alias_conflict", __import__("json").loads(candidate["reason_codes_json"]))

    def test_scan_invalidates_existing_provisional_group_after_cannot_link(self):
        text = "白袍老者出现。白袍老者随后出现。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        first = text.index("白袍老者")
        second = text.index("白袍老者", first + 1)
        self._insert_observation("elder1", "白袍老者", first)
        self._insert_observation("elder2", "白袍老者", second)
        group = er.create_provisional_name(
            self.conn,
            "p1",
            "白袍老者",
            ["elder1", "elder2"],
            expected_version=0,
        )
        state = er.get_resolution_state(self.conn, "p1")
        self._insert_pending_candidate(
            "reject_pair",
            "elder1",
            "elder2",
            generation=state["generation"],
            resolver=state["resolver_version"],
        )
        er.decide_candidate(
            self.conn,
            "p1",
            "reject_pair",
            action="reject",
            expected_version=state["version"],
            expected_candidate_version=1,
            create_cannot_link=True,
        )

        er.scan_project(self._factory, "p1", owner_token="invalidate-cannot-owner")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships WHERE provisional_name_id=? AND active=1",
                (group["id"],),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT active FROM entity_provisional_names WHERE id=?", (group["id"],)
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_resolution_events WHERE action='provisional_invalidate'"
            ).fetchone()[0],
            1,
        )

    def test_scan_invalidates_existing_group_for_two_same_name_participants_in_one_clause(self):
        text = "白袍老者对另一位白袍老者点头。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        first = text.index("白袍老者")
        second = text.index("白袍老者", first + 1)
        self._insert_observation("elder1", "白袍老者", first)
        self._insert_observation("elder2", "白袍老者", second)
        group = er.create_provisional_name(
            self.conn,
            "p1",
            "白袍老者",
            ["elder1", "elder2"],
            expected_version=0,
        )

        er.scan_project(self._factory, "p1", owner_token="invalidate-clause-owner")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM entity_provisional_memberships WHERE provisional_name_id=? AND active=1",
                (group["id"],),
            ).fetchone()[0],
            0,
        )

    def test_pending_summary_matches_current_generation_visible_items(self):
        text = "甲乙。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation("a", "甲", 0)
        self._insert_observation("b", "乙", 1)
        er.ensure_resolution_state(self.conn, "p1")
        self.conn.execute(
            """UPDATE entity_resolution_state
               SET generation=2,text_revision=1,resolver_version='entity-resolution-v1',
                   scan_status='completed' WHERE project_id='p1'"""
        )
        self._insert_pending_candidate("old", "a", "b", generation=1)
        self._insert_pending_candidate("current", "b", "a", generation=2)

        listing = er.list_resolutions(self.conn, "p1", status="pending")
        self.assertEqual([item["id"] for item in listing["items"]], ["current"])
        self.assertEqual(listing["summary"]["pending"], len(listing["items"]))

    def test_rescan_refresh_invalidates_the_previous_pending_candidate_version(self):
        left, right = "\u7532", "\u4e59"
        text = left + "\u5c31\u662f" + right + "\u3002"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation("a", left, 0, sect="")
        self._insert_observation("b", right, text.index(right), sect="")
        self.conn.execute(
            "INSERT INTO edges (id,source,target,label,project_id) "
            "VALUES ('block','a','b','related','p1')"
        )

        er.scan_project(self._factory, "p1", owner_token="first-scan")
        first = dict(
            self.conn.execute("SELECT * FROM entity_resolution_candidates").fetchone()
        )
        self.assertEqual(first["status"], "pending")

        er.scan_project(self._factory, "p1", owner_token="second-scan")
        refreshed = dict(
            self.conn.execute("SELECT * FROM entity_resolution_candidates").fetchone()
        )
        self.assertGreater(refreshed["version"], first["version"])
        state = er.get_resolution_state(self.conn, "p1")
        with self.assertRaises(er.CandidateVersionConflict):
            er.decide_candidate(
                self.conn,
                "p1",
                refreshed["id"],
                action="accept",
                expected_version=state["version"],
                expected_candidate_version=first["version"],
                override_blockers=True,
            )

    def test_scan_loads_and_hashes_authoritative_text_at_most_once(self):
        text = "甲与乙相遇。"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        self._insert_observation("a", "甲", 0)
        self._insert_observation("b", "乙", 2)
        original = er._load_authoritative_text
        calls = []

        def counted(conn, project_id):
            calls.append(project_id)
            return original(conn, project_id)

        er._load_authoritative_text = counted
        try:
            er.scan_project(self._factory, "p1", owner_token="one-authority-load")
        finally:
            er._load_authoritative_text = original
        self.assertLessEqual(len(calls), 1)

    def test_actual_scan_bounds_same_clause_identity_work_without_trimming_strong_results(self):
        labels = [chr(0x4E00 + index) for index in range(300)]
        text = "".join(labels) + "\u3002"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        for position, label in enumerate(labels):
            self._insert_observation(f"node_{position}", label, position, sect="")

        original = er.find_strict_identity_evidence
        calls = 0

        def counted(*args, **kwargs):
            nonlocal calls
            calls += 1
            return original(*args, **kwargs)

        er.find_strict_identity_evidence = counted
        try:
            result = er.scan_project(self._factory, "p1", owner_token="bounded-owner")
        finally:
            er.find_strict_identity_evidence = original
        self.assertEqual(result["status"], "completed")
        self.assertLessEqual(calls, len(labels) * 70)

    def test_scan_candidate_and_provisional_apply_roll_back_if_finish_cas_is_lost(self):
        surface = "\u767d\u888d\u8001\u8005"
        text = surface + "\u51fa\u73b0\u3002" + surface + "\u518d\u6b21\u51fa\u73b0\u3002"
        self.conn.execute(
            "INSERT INTO project_text (project_id,text,revision,content_hash) VALUES ('p1',?,1,?)",
            (text, er.text_hash(text)),
        )
        first = text.index(surface)
        second = text.index(surface, first + 1)
        self._insert_observation("elder1", surface, first)
        self._insert_observation("elder2", surface, second)

        original = er._append_event

        def interfere(conn, project_id, **kwargs):
            event_id = original(conn, project_id, **kwargs)
            if kwargs.get("action") == "scan_provisional_sync":
                conn.execute(
                    "UPDATE entity_resolution_state SET project_generation=project_generation+1 "
                    "WHERE project_id=?",
                    (project_id,),
                )
            return event_id

        er._append_event = interfere
        try:
            with self.assertRaises(er.ScanCASConflict):
                er.scan_project(self._factory, "p1", owner_token="lost-finish-cas")
        finally:
            er._append_event = original

        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM entity_provisional_names").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM entity_resolution_events").fetchone()[0],
            0,
        )
        self.assertEqual(er.get_resolution_state(self.conn, "p1")["scan_status"], "failed")


if __name__ == "__main__":
    unittest.main()
