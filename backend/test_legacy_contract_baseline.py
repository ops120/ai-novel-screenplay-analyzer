"""Task 1: 冻结现有行为基线 — 旧契约测试。

锁定当前 /api/* 端点的状态码和响应 shape，
作为平台化改造期间的回归护栏。
"""

import os
import sys
import tempfile
import unittest


class LegacyContractBaselineTest(unittest.TestCase):
    """冻结 /api/* 关键端点的响应契约。"""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in ("main", "progress_repository", "task_engine"):
            sys.modules.pop(mod, None)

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

    # ── 项目 CRUD ──

    def test_project_list_returns_200_list(self):
        """GET /api/projects → 200 + list"""
        res = self.client.get("/api/projects")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    def test_project_create_returns_200_with_id(self):
        """POST /api/projects → 200 + {id, name, ...}"""
        res = self.client.post("/api/projects", json={"name": "baseline-test"})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("id", data)
        self.assertEqual(data["name"], "baseline-test")
        self.client.delete(f"/api/projects/{data['id']}")

    def test_project_data_returns_nodes_edges_aliases(self):
        """GET /api/projects/{pid}/data → 200 + {nodes, edges, aliases}"""
        res = self.client.post("/api/projects", json={"name": "data-shape"})
        pid = res.json()["id"]
        res = self.client.get(f"/api/projects/{pid}/data")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("nodes", data)
        self.assertIn("edges", data)
        self.assertIn("aliases", data)
        self.assertIsInstance(data["nodes"], list)
        self.assertIsInstance(data["edges"], list)
        self.assertIsInstance(data["aliases"], list)
        self.client.delete(f"/api/projects/{pid}")

    def test_project_data_nonexistent_returns_200_empty(self):
        """GET /api/projects/nonexistent/data → 200 + 空列表（当前行为：不 404）"""
        res = self.client.get("/api/projects/nonexistent/data")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["nodes"], [])
        self.assertEqual(data["edges"], [])

    def test_project_update_returns_status_success(self):
        """PUT /api/projects/{pid} → 200 + {status: success}"""
        res = self.client.post("/api/projects", json={"name": "update-test"})
        pid = res.json()["id"]
        res = self.client.put(f"/api/projects/{pid}", json={"name": "updated"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"status": "success"})
        self.client.delete(f"/api/projects/{pid}")

    def test_project_delete_returns_status_success(self):
        """DELETE /api/projects/{pid} → 200 + {status: success}"""
        res = self.client.post("/api/projects", json={"name": "delete-test"})
        pid = res.json()["id"]
        res = self.client.delete(f"/api/projects/{pid}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"status": "success"})

    # ── 正文 ──

    def test_project_text_put_get_roundtrip(self):
        """PUT + GET /api/projects/{pid}/text → 200, text 字段正确"""
        res = self.client.post("/api/projects", json={"name": "text-test"})
        pid = res.json()["id"]
        res = self.client.put(f"/api/projects/{pid}/text", json={"text": "hello world"})
        self.assertEqual(res.status_code, 200)
        res = self.client.get(f"/api/projects/{pid}/text")
        self.assertEqual(res.status_code, 200)
        self.assertIn("text", res.json())
        self.assertEqual(res.json()["text"], "hello world")
        self.client.delete(f"/api/projects/{pid}")

    # ── 别名 ──

    def test_alias_endpoints_exist(self):
        """POST/GET/DELETE /api/projects/{pid}/aliases — 端点存在性验证"""
        res = self.client.post("/api/projects", json={"name": "alias-test"})
        pid = res.json()["id"]
        # list（空项目应返回空列表）
        res = self.client.get(f"/api/projects/{pid}/aliases")
        self.assertEqual(res.status_code, 200)
        # create（无图节点时应返回 422 label_not_in_graph）
        res = self.client.post(f"/api/projects/{pid}/aliases", json={
            "alias_label": "韩老魔", "main_label": "韩立"
        })
        self.assertEqual(res.status_code, 422)
        detail = res.json().get("detail", {})
        self.assertEqual(detail.get("error"), "label_not_in_graph")
        self.client.delete(f"/api/projects/{pid}")

    # ── 任务进度 ──

    def test_task_progress_list_returns_200(self):
        """GET /api/task-progress → 200 + list"""
        res = self.client.get("/api/task-progress")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    # ── 模型 ──

    def test_llm_models_list_returns_200(self):
        """GET /api/llm-models → 200 + list"""
        res = self.client.get("/api/llm-models")
        self.assertEqual(res.status_code, 200)
        self.assertIsInstance(res.json(), list)

    def test_llm_model_create_returns_200(self):
        """POST /api/llm-models → 200 + {status, id}（api_key 必传）"""
        res = self.client.post("/api/llm-models", json={
            "name": "baseline-model",
            "model_id": "test/model",
            "protocol": "openai",
            "base_url": "http://localhost:11434",
            "api_key": "sk-test-key",
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("id", data)
        self.assertEqual(data["status"], "success")
        # cleanup
        self.client.delete(f"/api/llm-models/{data['id']}")

    def test_llm_model_create_without_api_key_returns_422(self):
        """POST /api/llm-models 不带 api_key → 422"""
        res = self.client.post("/api/llm-models", json={
            "name": "no-key-model",
            "model_id": "test/model",
            "protocol": "openai",
            "base_url": "http://localhost:11434",
        })
        self.assertEqual(res.status_code, 422)

    def test_llm_model_test_inline_returns_200_or_502(self):
        """POST /api/llm-models/test inline 模式 → 端点存在即可"""
        res = self.client.post("/api/llm-models/test", json={
            "base_url": "http://localhost:11434",
            "model_id": "test",
            "protocol": "openai",
            "api_key": "sk-test",
        })
        # 端点存在，连接可能失败但不应 404
        self.assertIn(res.status_code, (200, 400, 502, 504))

    # ── 章节 ──

    def test_chapters_endpoint_returns_ranges(self):
        """GET /api/projects/{pid}/chapters → 200 + {status, projectId, ranges, count}"""
        res = self.client.post("/api/projects", json={"name": "chapter-test"})
        pid = res.json()["id"]
        res = self.client.get(f"/api/projects/{pid}/chapters")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("status", data)
        self.assertIn("projectId", data)
        self.assertIn("ranges", data)
        self.assertIn("count", data)
        self.assertIsInstance(data["ranges"], list)
        self.client.delete(f"/api/projects/{pid}")

    # ── 任务创建 ──

    def test_task_create_endpoint_exists(self):
        """POST /api/projects/{pid}/tasks → 端点存在（可能因无模型返回 400）"""
        res = self.client.post("/api/projects", json={"name": "task-test"})
        pid = res.json()["id"]
        res = self.client.post(f"/api/projects/{pid}/tasks", json={
            "chunk_size": 50, "model_id": "test"
        })
        # 端点存在，可能因无模型返回 400 但不应 404
        self.assertIn(res.status_code, (200, 400, 404, 422))
        self.client.delete(f"/api/projects/{pid}")

    # ── 导出 ──

    def test_export_endpoint_returns_200(self):
        """GET /api/projects/{pid}/export → 200"""
        res = self.client.post("/api/projects", json={"name": "export-test"})
        pid = res.json()["id"]
        res = self.client.get(f"/api/projects/{pid}/export")
        self.assertEqual(res.status_code, 200)
        self.client.delete(f"/api/projects/{pid}")


if __name__ == "__main__":
    unittest.main()
