"""Tests for analysis_core -- pure logic, no FastAPI dependency."""

import json
import unittest

import analysis_core


class CanonicalDirectionTest(unittest.TestCase):
    def test_stable_direction(self):
        """canonical_direction is deterministic: same inputs always produce same output."""
        label_of = {"han_li": "韩立", "nan_gong": "南宫婉"}
        s1, t1 = analysis_core.canonical_direction("han_li", "nan_gong", label_of)
        s2, t2 = analysis_core.canonical_direction("nan_gong", "han_li", label_of)
        # Both orderings must produce the same canonical direction
        self.assertEqual((s1, t1), (s2, t2))

    def test_same_label_falls_back_to_id(self):
        label_of = {"a": "X", "b": "X"}
        s, t = analysis_core.canonical_direction("b", "a", label_of)
        self.assertEqual((s, t), ("a", "b"))

    def test_missing_label_uses_id(self):
        s, t = analysis_core.canonical_direction("z_thing", "a_thing", {})
        self.assertEqual((s, t), ("a_thing", "z_thing"))

    def test_same_node_returns_same(self):
        s, t = analysis_core.canonical_direction("a", "a", {})
        self.assertEqual(s, "a")
        self.assertEqual(t, "a")


class DetectChapterRangesTest(unittest.TestCase):
    def test_empty_text(self):
        self.assertEqual(analysis_core.detect_chapter_ranges(""), [])

    def test_none_input(self):
        self.assertEqual(analysis_core.detect_chapter_ranges(None), [])

    def test_single_chapter(self):
        text = "第一章 开始\n这是正文"
        ranges = analysis_core.detect_chapter_ranges(text)
        self.assertEqual(len(ranges), 1)
        self.assertIn("第一章", ranges[0]["chapter"])
        self.assertEqual(ranges[0]["start"], 0)

    def test_multiple_chapters_sorted_by_start(self):
        text = "第一章 开始\nabc\n第三章 结束"
        ranges = analysis_core.detect_chapter_ranges(text)
        self.assertEqual(len(ranges), 2)
        self.assertLess(ranges[0]["start"], ranges[1]["start"])

    def test_preface(self):
        text = "序言\n一些前言\n第一章 正文"
        ranges = analysis_core.detect_chapter_ranges(text)
        self.assertTrue(any("序" in r["chapter"] for r in ranges))


class GetChapterForChunkTest(unittest.TestCase):
    def test_no_ranges(self):
        self.assertEqual(analysis_core.get_chapter_for_chunk(0, 1000, []), "")

    def test_negative_index(self):
        self.assertEqual(analysis_core.get_chapter_for_chunk(-1, 1000, [{"chapter": "A", "start": 0}]), "")

    def test_zero_chunk_size(self):
        self.assertEqual(analysis_core.get_chapter_for_chunk(0, 0, [{"chapter": "A", "start": 0}]), "")

    def test_first_chunk_gets_first_chapter(self):
        ranges = [{"chapter": "第一章", "start": 0}, {"chapter": "第二章", "start": 5000}]
        ch = analysis_core.get_chapter_for_chunk(0, 1000, ranges)
        self.assertEqual(ch, "第一章")

    def test_chunk_in_second_chapter(self):
        ranges = [{"chapter": "第一章", "start": 0}, {"chapter": "第二章", "start": 5000}]
        ch = analysis_core.get_chapter_for_chunk(5, 1000, ranges)  # start=5000
        self.assertEqual(ch, "第二章")

    def test_chunk_before_first_chapter(self):
        ranges = [{"chapter": "第一章", "start": 100}]
        ch = analysis_core.get_chapter_for_chunk(0, 50, ranges)  # start=0 < 100
        self.assertEqual(ch, "第一章")


class ComputeChunkIndexByChapterTest(unittest.TestCase):
    def test_no_ranges_returns_zero(self):
        self.assertEqual(analysis_core.compute_chunk_index_by_chapter([], 0, 0, 0), 0)

    def test_returns_1_based_index(self):
        ranges = [{"chapter": "A", "start": 0}, {"chapter": "B", "start": 100}]
        self.assertEqual(analysis_core.compute_chunk_index_by_chapter(ranges, 0, 0, 0), 1)
        self.assertEqual(analysis_core.compute_chunk_index_by_chapter(ranges, 100, 0, 0), 2)


class ParseAnalyzePayloadTest(unittest.TestCase):
    def test_valid_json_object(self):
        raw = json.dumps({
            "nodes": [{"id": "a", "label": "A", "sect": "S"}],
            "edges": [{"source": "a", "target": "b", "label": "knows"}],
        })
        result = analysis_core.parse_analyze_payload(raw)
        self.assertEqual(len(result.nodes), 1)
        self.assertEqual(result.nodes[0].id, "a")
        self.assertEqual(result.edges[0].source, "a")

    def test_json_with_surrounding_text(self):
        raw = 'Some preamble {"nodes": [{"id":"x","label":"X"}], "edges": []} trailing'
        result = analysis_core.parse_analyze_payload(raw)
        self.assertEqual(len(result.nodes), 1)

    def test_json_with_think_block(self):
        raw = '<think>Let me think...</think>\n{"nodes": [{"id":"x","label":"X"}], "edges": []}'
        result = analysis_core.parse_analyze_payload(raw)
        self.assertEqual(len(result.nodes), 1)

    def test_no_json_raises(self):
        with self.assertRaises(ValueError):
            analysis_core.parse_analyze_payload("no json here at all")

    def test_partial_salvage_keeps_valid_items(self):
        raw = json.dumps({
            "nodes": [
                {"id": "good", "label": "Good"},
                {"label": "MissingId"},  # no id
            ],
            "edges": [],
        })
        result = analysis_core.parse_analyze_payload(raw)
        self.assertEqual(len(result.nodes), 1)
        self.assertEqual(result.nodes[0].id, "good")

    def test_all_invalid_raises(self):
        raw = json.dumps({
            "nodes": [{"label": "NoId"}],
            "edges": [{"label": "NoSrc"}],
        })
        with self.assertRaises(ValueError):
            analysis_core.parse_analyze_payload(raw)


class SalvagePartialResponseTest(unittest.TestCase):
    def test_valid_nodes_and_edges(self):
        data = {
            "nodes": [{"id": "a", "label": "A"}],
            "edges": [{"source": "a", "target": "b", "label": "L"}],
        }
        nodes, edges, total = analysis_core.salvage_partial_response(data)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(len(edges), 1)
        self.assertEqual(total, 2)

    def test_node_missing_id_skipped(self):
        data = {"nodes": [{"label": "NoId"}], "edges": []}
        nodes, edges, total = analysis_core.salvage_partial_response(data)
        self.assertEqual(len(nodes), 0)
        self.assertEqual(total, 1)

    def test_edge_missing_target_skipped(self):
        data = {"nodes": [], "edges": [{"source": "a", "label": "L"}]}
        nodes, edges, total = analysis_core.salvage_partial_response(data)
        self.assertEqual(len(edges), 0)

    def test_proto_pollution_id_rejected(self):
        data = {"nodes": [{"id": "__proto__", "label": "bad"}], "edges": []}
        nodes, edges, total = analysis_core.salvage_partial_response(data)
        self.assertEqual(len(nodes), 0)


class BuildChunkPromptTest(unittest.TestCase):
    def test_with_chapter(self):
        text, ch = analysis_core.build_chunk_prompt("hello", "Chapter 1")
        self.assertIn("[current chapter:Chapter 1]", text)
        self.assertIn("hello", text)
        self.assertEqual(ch, "Chapter 1")

    def test_without_chapter(self):
        text, ch = analysis_core.build_chunk_prompt("hello", "")
        self.assertIn("[current chapter:unknown]", text)
        self.assertEqual(ch, "")

    def test_empty_text(self):
        text, ch = analysis_core.build_chunk_prompt("", "Ch1")
        self.assertEqual(text, "[current chapter:Ch1]")


class NormalizeEntityNodesTest(unittest.TestCase):
    def test_basic_normalization(self):
        from analysis_core import AnalyzeNodeDTO, normalize_entity_nodes
        nodes = [AnalyzeNodeDTO(id="a", label=" A ", sect=" S ", chapter="")]
        result = normalize_entity_nodes(nodes, fallback_chapter="Ch1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].label, "A")
        self.assertEqual(result[0].sect, "S")
        self.assertEqual(result[0].chapter, "Ch1")  # fallback

    def test_sect_unknown_default(self):
        from analysis_core import AnalyzeNodeDTO, normalize_entity_nodes
        nodes = [AnalyzeNodeDTO(id="a", label="A")]
        result = normalize_entity_nodes(nodes)
        self.assertEqual(result[0].sect, "unknown")


class StandardizeRelationshipsTest(unittest.TestCase):
    def test_remapping(self):
        from analysis_core import AnalyzeEdgeDTO, standardize_relationships
        edges = [AnalyzeEdgeDTO(source="old_a", target="old_b", label="L")]
        node_id_map = {"old_a": "new_a", "old_b": "new_b"}
        result = standardize_relationships(edges, node_id_map, {}, "Ch1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].source, "new_a")
        self.assertEqual(result[0].target, "new_b")

    def test_self_loop_excluded(self):
        from analysis_core import AnalyzeEdgeDTO, standardize_relationships
        edges = [AnalyzeEdgeDTO(source="a", target="a", label="self")]
        result = standardize_relationships(edges, {}, {})
        self.assertEqual(len(result), 0)

    def test_fallback_chapter(self):
        from analysis_core import AnalyzeEdgeDTO, standardize_relationships
        edges = [AnalyzeEdgeDTO(source="a", target="b", label="L", chapter="")]
        result = standardize_relationships(edges, {}, {}, fallback_chapter="DefaultCh")
        self.assertEqual(result[0].chapter, "DefaultCh")


if __name__ == "__main__":
    unittest.main()
