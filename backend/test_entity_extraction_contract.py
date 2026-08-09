"""Contract tests for source spans returned by the extraction model."""

from __future__ import annotations

import asyncio
import importlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pydantic import ValidationError


class EntityExtractionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory(prefix="storymap_span_contract_")
        cls._old_db = os.environ.get("STORYMAP_DB")
        os.environ["STORYMAP_DB"] = os.path.join(cls._temp_dir.name, "storymap.db")

        backend_dir = str(Path(__file__).resolve().parent)
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        for module_name in ("main", "progress_repository", "task_engine"):
            sys.modules.pop(module_name, None)
        with redirect_stdout(io.StringIO()):
            cls.main = importlib.import_module("main")

    @classmethod
    def tearDownClass(cls):
        for module_name in ("main", "progress_repository", "task_engine"):
            sys.modules.pop(module_name, None)
        if cls._old_db is None:
            os.environ.pop("STORYMAP_DB", None)
        else:
            os.environ["STORYMAP_DB"] = cls._old_db
        cls._temp_dir.cleanup()

    def test_node_and_edge_spans_are_optional_for_legacy_payloads(self):
        node = self.main.AnalyzeNode(id="hanli", label="韩立")
        edge = self.main.AnalyzeEdge(source="hanli", target="nangongwan")

        self.assertIsNone(node.start)
        self.assertIsNone(node.end)
        self.assertIsNone(edge.start)
        self.assertIsNone(edge.end)

    def test_node_and_edge_accept_zero_based_half_open_spans(self):
        node = self.main.AnalyzeNode(
            id="hanli", label="韩立", start=0, end=2,
        )
        edge = self.main.AnalyzeEdge(
            source="hanli", target="nangongwan", start=3, end=12,
        )
        empty = self.main.AnalyzeNode(
            id="unknown", label="无名者", start=7, end=7,
        )

        self.assertEqual((node.start, node.end), (0, 2))
        self.assertEqual((edge.start, edge.end), (3, 12))
        self.assertEqual((empty.start, empty.end), (7, 7))

    def test_node_rejects_end_before_start(self):
        with self.assertRaisesRegex(ValidationError, "end.*start"):
            self.main.AnalyzeNode(
                id="hanli", label="韩立", start=8, end=3,
            )

    def test_edge_rejects_end_before_start(self):
        with self.assertRaisesRegex(ValidationError, "end.*start"):
            self.main.AnalyzeEdge(
                source="hanli", target="nangongwan", start=8, end=3,
            )

    def test_json_retry_prompt_preserves_the_span_and_id_contract(self):
        prompts = []

        def fake_call(_model_id, system_prompt, _text):
            prompts.append(system_prompt)
            if len(prompts) == 1:
                return "not-json"
            return '{"nodes":[],"edges":[]}'

        request = self.main.AnalyzeRequest(
            model_id="registered-model",
            system_prompt="extract graph",
            text="韩立遇见南宫婉。",
        )
        with mock.patch.object(self.main, "_call_llm", side_effect=fake_call):
            with redirect_stdout(io.StringIO()):
                result = asyncio.run(self.main._analyze_with_llm(request))

        self.assertEqual(result.nodes, [])
        self.assertEqual(len(prompts), 2)
        retry_prompt = prompts[1]
        self.assertIn('"start":0', retry_prompt)
        self.assertIn('"end":2', retry_prompt)
        self.assertIn("原始切片正文", retry_prompt)
        self.assertIn("不包含章节前缀", retry_prompt)
        self.assertIn('"id":"hanli"', retry_prompt)
        self.assertNotIn("han_li", retry_prompt)


if __name__ == "__main__":
    unittest.main()
