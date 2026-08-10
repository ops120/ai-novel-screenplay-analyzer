"""Regression tests for /api/llm-models/test：inline 凭证模式 + 向后兼容 registered 模式。"""

import os
import sqlite3
import tempfile
import unittest

from test_project_description import _bootstrap_app, _import_main_with_db


class LlmTestEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(prefix="storymap_llmtest_", suffix=".db", delete=False)
        self.tmp.close()
        self.main = _import_main_with_db(self.tmp.name)
        self.main.init_db()
        self.client = _bootstrap_app(self.main)

    def tearDown(self):
        self.client.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.tmp.name + suffix)
            except FileNotFoundError:
                pass

    def _post(self, body):
        return self.client.post("/api/llm-models/test", json=body)

    def test_inline_creds_bypass_registered_lookup(self):
        """inline 凭证 + 不可达 base_url → 走到上游调用（502 upstream_error），而不是 422 model_not_registered。"""
        r = self._post({
            "model_id": "any-upstream-model",
            "api_key": "sk-fake",
            "base_url": "http://127.0.0.1:1",  # 端口 1 立即 connection refused
            "protocol": "openai",
        })
        self.assertEqual(r.status_code, 502)
        detail = r.json()["detail"]
        self.assertEqual(detail["error"], "upstream_error")
        self.assertIn("上游 LLM 调用失败", detail["message"])

    def test_registered_unknown_model_still_returns_model_not_registered(self):
        """仅传 model_id（registered 模式）且未注册 → 422 model_not_registered（向后兼容）。"""
        r = self._post({"model_id": "not-a-real-id"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["detail"]["error"], "model_not_registered")

    def test_empty_credentials_yield_clear_message(self):
        """完全空 body → 422 missing_credentials，明确提示用户填写。"""
        r = self._post({})
        self.assertEqual(r.status_code, 422)
        detail = r.json()["detail"]
        self.assertEqual(detail["error"], "missing_credentials")
        self.assertIn("API Key", detail["message"])

    def test_partial_inline_falls_back_to_registered(self):
        """inline 三项缺一 → 走 registered 查找（422 model_not_registered）。"""
        # 缺 api_key
        r = self._post({"model_id": "x", "base_url": "https://example.com/v1", "protocol": "openai"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["detail"]["error"], "model_not_registered")


if __name__ == "__main__":
    unittest.main()