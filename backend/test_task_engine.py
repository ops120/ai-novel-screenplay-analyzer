"""v27 backend task engine end-to-end tests.

Coverage:
- POST/GET/PATCH/DELETE /api/projects/{pid}/tasks endpoint contract.
- 409 uniqueness on second active task.
- Run 10 chunks with a mocked _analyze_with_llm (no real LLM key).
- 3 consecutive 429/503 -> degraded=true and effective_concurrency=1.
- Pause/resume/cancel state machine; cancel preserves DB row until DELETE.
- Restart simulation: queued/running/paused -> interrupted via mark_stale_tasks_interrupted.
- retry remap helper correctness (port of JS remapFailureIndexes).
"""

import asyncio
import os
import sys
import tempfile
import json
import unittest
from unittest import mock


def _make_project(client, name):
    res = client.post("/api/projects", json={"name": name})
    if res.status_code == 409:
        # Task 12: project with this name already exists (soft-deleted or leftover)
        # Use a unique name instead
        import time as _t
        name = f"{name}-{int(_t.time() * 1000000) % 10000000}"
        res = client.post("/api/projects", json={"name": name})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _put_text(client, pid, text, encoding="utf-8"):
    return client.put(
        f"/api/projects/{pid}/text",
        json={"text": text, "encoding": encoding},
    )


def _register_llm(client, model_id="m1"):
    """Register a dummy LLM and return the server-issued id."""
    r = client.post(
        "/api/llm-models",
        json={
            "name": "mock-model",
            "protocol": "openai",
            "api_key": "test-key-dummy",
            "base_url": "http://127.0.0.1:1/v1",
            "model_id": "gpt-test",
            "is_default": 0,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _chunk_text(chars, chunk_size):
    """Return exactly `chars` characters."""
    return ("abcdefghij" * ((chars // 10) + 1))[:chars]


def _run_async(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class TaskEngineApiTest(unittest.TestCase):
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
        self.pid = _make_project(self.client, f"engine-{id(self)}")
        self.llm_id = _register_llm(self.client, "m1")
        # 10000 chars = 10 chunks at chunkSize=1000
        self.text = _chunk_text(10000, 1000)
        r = _put_text(self.client, self.pid, self.text)
        self.assertEqual(r.status_code, 200, r.text)
        # Reset engine state between tests.
        import task_engine
        task_engine.RUNNERS.clear()

    def tearDown(self):
        import task_engine
        task_engine.RUNNERS.clear()

    # -------- remap_indexes unit tests --------

    def test_remap_indexes_same_size_returns_identical(self):
        import task_engine
        self.assertEqual(
            task_engine.remap_indexes([0, 1, 2, 3], 500, 500),
            [0, 1, 2, 3],
        )

    def test_remap_indexes_smaller_new_size_expands(self):
        """old=500, new=250 -> each old chunk [i*500, (i+1)*500) covers new chunks [2i, 2i+1]."""
        import task_engine
        self.assertEqual(
            task_engine.remap_indexes([0, 1], 500, 250),
            [0, 1, 2, 3],
        )

    def test_remap_indexes_larger_new_size_collapses(self):
        """old=250, new=500 -> chunks 0,1 in old map to new chunk 0."""
        import task_engine
        self.assertEqual(
            task_engine.remap_indexes([0, 1, 2], 250, 500),
            [0, 1],
        )

    def test_remap_indexes_deduplicates(self):
        import task_engine
        # old=500, new=250; two adjacent old chunks [0] and [1] both touch new chunk 2.
        self.assertEqual(
            task_engine.remap_indexes([0, 1], 500, 250),
            [0, 1, 2, 3],
        )

    def test_remap_indexes_invalid_inputs(self):
        import task_engine
        self.assertEqual(task_engine.remap_indexes(None, 100, 50), [])
        self.assertEqual(task_engine.remap_indexes([], 100, 50), [])
        self.assertEqual(task_engine.remap_indexes([0], 0, 50), [])
        self.assertEqual(task_engine.remap_indexes([0], 100, 0), [])

    # -------- POST/GET/PATCH/DELETE contract --------

    def test_create_task_persists_row_and_returns_id(self):
        res = self.client.post(
            f"/api/projects/{self.pid}/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 2,
                "llm_model_id": self.llm_id,
                "system_prompt": "extract nodes/edges",
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["totalChunks"], 10)
        task_id = body["taskId"]

        # GET sees the row.
        got = self.client.get(f"/api/projects/{self.pid}/tasks")
        self.assertEqual(got.status_code, 200, got.text)
        tasks = got.json()["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["taskId"], task_id)
        self.assertEqual(tasks[0]["kind"], "analyze")
        self.assertEqual(tasks[0]["chunkSize"], 1000)

    def test_second_active_task_returns_409(self):
        # 20 chunks x 1000 chars + slow LLM so first task is still active.
        big_text = _chunk_text(20000, 1000)
        r = _put_text(self.client, self.pid, big_text)
        self.assertEqual(r.status_code, 200, r.text)

        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            await asyncio.sleep(0.5)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res1 = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
            self.assertEqual(res1.status_code, 200, res1.text)
            self._wait_running(res1.json()["taskId"], timeout_s=2)
        # Second create while the first is still queued/running/paused -> 409.
        res2 = self.client.post(
            f"/api/projects/{self.pid}/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
            },
        )
        self.assertEqual(res2.status_code, 409, res2.text)
        self.assertEqual(res2.json()["detail"]["error"], "task_already_active")

    def test_create_on_missing_project_404(self):
        res = self.client.post(
            "/api/projects/no-such-pid/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
            },
        )
        self.assertEqual(res.status_code, 404, res.text)
        self.assertEqual(res.json()["detail"]["error"], "project_not_found")

    def test_create_without_text_404(self):
        # Create a project without importing text.
        pid2 = _make_project(self.client, f"no-text-{id(self)}")
        res = self.client.post(
            f"/api/projects/{pid2}/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
            },
        )
        self.assertEqual(res.status_code, 404, res.text)
        self.assertEqual(res.json()["detail"]["error"], "project_text_not_found")

    def test_delete_task_removes_row(self):
        # Use bigger text so the task is still running when we cancel.
        big_text = _chunk_text(20000, 1000)
        r = _put_text(self.client, self.pid, big_text)
        self.assertEqual(r.status_code, 200, r.text)

        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            await asyncio.sleep(0.5)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
        task_id = res.json()["taskId"]
        # Wait briefly to ensure task has started.
        self._wait_running(task_id, timeout_s=2)
        # Cancel first (the task is queued/running)
        self.client.patch(
            f"/api/projects/{self.pid}/tasks/{task_id}",
            json={"action": "cancel"},
        )
        # Delete
        dres = self.client.delete(f"/api/projects/{self.pid}/tasks/{task_id}")
        self.assertEqual(dres.status_code, 200, dres.text)
        # GET should now return empty list
        got = self.client.get(f"/api/projects/{self.pid}/tasks")
        self.assertEqual(got.json()["tasks"], [])

    def test_patch_actions_on_terminal_task_409(self):
        res = self.client.post(
            f"/api/projects/{self.pid}/tasks",
            json={
                "kind": "analyze",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
            },
        )
        task_id = res.json()["taskId"]
        # Cancel -> terminal
        self.client.patch(
            f"/api/projects/{self.pid}/tasks/{task_id}",
            json={"action": "cancel"},
        )
        # Try pause -> 409
        pres = self.client.patch(
            f"/api/projects/{self.pid}/tasks/{task_id}",
            json={"action": "pause"},
        )
        self.assertEqual(pres.status_code, 409, pres.text)
        self.assertEqual(pres.json()["detail"]["error"], "action_not_allowed")

    # -------- Runner end-to-end with mock LLM --------

    def test_runner_processes_all_chunks(self):
        import main
        from main import AnalyzeResponse, AnalyzeNode, AnalyzeEdge

        async def fake_analyze(req):
            await asyncio.sleep(0)  # yield
            # Return one node + one edge per chunk so persist path runs.
            return AnalyzeResponse(
                nodes=[AnalyzeNode(id="x", label="X", sect="s", chapter=req.chunk_chapter or "")],
                edges=[AnalyzeEdge(source="x", target="x", label="self")],  # will be skipped by source==target
            )

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 2,
                    "llm_model_id": self.llm_id,
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            task_id = res.json()["taskId"]

            # Wait for completion
            self._wait_terminal(task_id, timeout_s=10)

            # Verify final state
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            tasks = got.json()["tasks"]
            self.assertEqual(len(tasks), 1)
            t = tasks[0]
            self.assertEqual(t["status"], "completed", f"final={t}")
            self.assertEqual(t["completed"], 10)
            self.assertEqual(t["successCount"], 10)
            self.assertEqual(t["failedCount"], 0)
            self.assertEqual(t["totalChunks"], 10)
            self.assertFalse(t["degraded"])

    def test_runner_three_429s_marks_degraded(self):
        # v2.8: 429 是 transient，会自动重试（最多 MAX_CHUNK_AUTO_RETRIES 次）。
        # rate_limit_count 仍按每次 429 累加；达到 RATE_LIMIT_WINDOW 即降级到 MIN_CONCURRENCY。
        # final failedCount 只记超出重试预算的最终失败（auto-restart 后大多被消化）。
        import main
        from main import AnalyzeResponse

        call_log = []

        class FakeRateLimit(Exception):
            status_code = 429

        async def fake_analyze(req):
            call_log.append(req.chunk_index)
            # First 3 calls (across all chunks) -> 429
            if len(call_log) <= 3:
                raise FakeRateLimit("rate limited")
            # After 3, succeed
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 3,
                    "llm_model_id": self.llm_id,
                },
            )
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=15)
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            t = got.json()["tasks"][0]
            self.assertTrue(t["degraded"], f"expected degraded, got {t}")
            self.assertEqual(t["rateLimitCount"], 3)
            self.assertEqual(t["completed"], 10)
            # v2.8: 429 自动重试后通常会被消化（auto-restart 也成功），
            # 最终 failedCount 可能远小于原始 429 次数。
            self.assertGreaterEqual(t["successCount"], 7)

    def test_runner_503_also_triggers_degraded(self):
        import main
        from main import AnalyzeResponse

        call_log = []

        class Fake503(Exception):
            status_code = 503

        async def fake_analyze(req):
            call_log.append(req.chunk_index)
            if len(call_log) <= 3:
                raise Fake503("upstream busy")
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 2,
                    "llm_model_id": self.llm_id,
                },
            )
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=15)
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            t = got.json()["tasks"][0]
            self.assertTrue(t["degraded"])

    def test_runner_failed_indexes_preserve_message_and_status(self):
        """v28: failed_indexes must surface per-chunk message + status to the UI.

        Before this, the backend stored only chunk indices (`[68, 76, ...]`)
        which made the UI fall back to "未知错误". Each failure must carry
        {chunkIndex, message, status} so TaskPanel can show the real reason.
        """
        import main
        from main import AnalyzeResponse

        class Fake429(Exception):
            status_code = 429

        async def fake_analyze(req):
            # Chunk 0 and 2 fail with 429 (rate limit); rest succeed.
            if req.chunk_index in (0, 2):
                raise Fake429("rate limited by upstream")
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 2,
                    "llm_model_id": self.llm_id,
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=15)
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            t = got.json()["tasks"][0]
            self.assertEqual(t["failedCount"], 2, f"expected 2 failures, got {t}")
            failed = t["failedIndexes"]
            self.assertEqual(len(failed), 2)
            for entry in failed:
                self.assertIsInstance(entry, dict,
                    f"failed_indexes entries must be dicts, got {entry!r}")
                self.assertIn("chunkIndex", entry)
                self.assertIn("message", entry)
                self.assertIn("status", entry)
            # chunkIndex set should be {0, 2}
            self.assertEqual({e["chunkIndex"] for e in failed}, {0, 2})
            # 429 must surface as status, message should mention rate/limit
            for entry in failed:
                self.assertEqual(entry["status"], 429)
                self.assertTrue(
                    entry["message"],
                    f"message must not be empty, got {entry!r}",
                )

    def test_process_chunk_plain_exception_message_not_none(self):
        """v28.1: plain exceptions (no .detail) must not surface literal "None"."""
        import task_engine

        class _Req:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        async def boom(req):
            raise ValueError("boom from upstream analysis")

        result = _run_async(task_engine._process_chunk(
            _Req, boom, idx=5, chunk_size=1000, chunk_text="some text",
            chapter="", llm_model_id="m", system_prompt="p",
            llm_request_timeout=5.0,
        ))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status_code"], 500)
        self.assertTrue(result["message"])
        self.assertNotEqual(result["message"], "None")
        self.assertIn("boom from upstream analysis", result["message"])

    def test_process_chunk_detail_dict_uses_detail_message(self):
        """v28.1: dict .detail keeps using detail.message (existing behavior)."""
        import task_engine

        class _Req:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        class WithDetail(Exception):
            status_code = 422

            def __init__(self):
                super().__init__("fallback text")
                self.detail = {"message": "detail says rejected"}

        async def boom(req):
            raise WithDetail()

        result = _run_async(task_engine._process_chunk(
            _Req, boom, idx=3, chunk_size=1000, chunk_text="some text",
            chapter="", llm_model_id="m", system_prompt="p",
            llm_request_timeout=5.0,
        ))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status_code"], 422)
        self.assertEqual(result["message"], "detail says rejected")

    def test_pause_resume(self):
        import main
        from main import AnalyzeResponse

        # 50 chunks x 1000 chars + slow LLM so we can pause mid-run.
        big_text = _chunk_text(50000, 1000)
        r = _put_text(self.client, self.pid, big_text)
        self.assertEqual(r.status_code, 200, r.text)

        async def fake_analyze(req):
            await asyncio.sleep(0.5)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
            task_id = res.json()["taskId"]
            # Give it a moment to start
            import time as _t
            _t.sleep(0.3)
            pres = self.client.patch(
                f"/api/projects/{self.pid}/tasks/{task_id}",
                json={"action": "pause"},
            )
            self.assertEqual(pres.status_code, 200, pres.text)
            _t.sleep(0.1)
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            self.assertEqual(got.json()["tasks"][0]["status"], "paused")
            rres = self.client.patch(
                f"/api/projects/{self.pid}/tasks/{task_id}",
                json={"action": "resume"},
            )
            self.assertEqual(rres.status_code, 200, rres.text)
            self._wait_terminal(task_id, timeout_s=60)
            t = self.client.get(f"/api/projects/{self.pid}/tasks").json()["tasks"][0]
            self.assertEqual(t["status"], "completed", f"final={t}")

    def test_cancel_preserves_results_then_delete(self):
        import main
        from main import AnalyzeResponse

        # Bigger text so cancel happens before task completes.
        big_text = _chunk_text(20000, 1000)
        r = _put_text(self.client, self.pid, big_text)
        self.assertEqual(r.status_code, 200, r.text)

        async def fake_analyze(req):
            await asyncio.sleep(0.5)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
            task_id = res.json()["taskId"]
            self._wait_running(task_id, timeout_s=2)
            cres = self.client.patch(
                f"/api/projects/{self.pid}/tasks/{task_id}",
                json={"action": "cancel"},
            )
            self.assertEqual(cres.status_code, 200, cres.text)
            import time as _t
            _t.sleep(0.5)
            t = self.client.get(f"/api/projects/{self.pid}/tasks").json()["tasks"][0]
            self.assertEqual(t["status"], "cancelled")
            self.client.delete(f"/api/projects/{self.pid}/tasks/{task_id}")
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            self.assertEqual(got.json()["tasks"], [])

    def test_retry_with_same_size_uses_indexes_directly(self):
        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "retry",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                    "old_chunk_size": 1000,
                    "failure_indexes": [1, 5, 9],
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["totalChunks"], 3)
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=10)
            t = self.client.get(f"/api/projects/{self.pid}/tasks").json()["tasks"][0]
            self.assertEqual(t["status"], "completed")
            self.assertEqual(t["totalChunks"], 3)
            self.assertEqual(t["completed"], 3)

    def test_retry_with_smaller_chunk_size_remaps(self):
        import main
        from main import AnalyzeResponse

        async def fake_analyze(req):
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            # old chunkSize=1000 -> new=500 -> each old index covers 2 new indexes.
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "retry",
                    "chunk_size": 500,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                    "old_chunk_size": 1000,
                    "failure_indexes": [0, 1],
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["totalChunks"], 4)
            self._wait_terminal(res.json()["taskId"], timeout_s=10)

    def test_retry_no_matching_indexes_400(self):
        # failure_indexes all out of range -> 400
        res = self.client.post(
            f"/api/projects/{self.pid}/tasks",
            json={
                "kind": "retry",
                "chunk_size": 1000,
                "concurrency": 1,
                "llm_model_id": self.llm_id,
                "old_chunk_size": 1000,
                "failure_indexes": [999, 1000, 1001],
            },
        )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual(res.json()["detail"]["error"], "no_matching_chunks")

    # -------- Continue with failed-chunk union (v28.2) --------

    def test_continue_without_failures_keeps_relative_counting(self):
        """kind=continue: completed 从 0 起算，last_completed 相对累加"""
        import main
        from main import AnalyzeResponse

        seen = []

        async def fake_analyze(req):
            seen.append(req.chunk_index)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "continue",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                    "start_index": 5,
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["totalChunks"], 5)
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=10)
            t = self.client.get(f"/api/projects/{self.pid}/tasks").json()["tasks"][0]
            self.assertEqual(t["status"], "completed")
            self.assertEqual(t["completed"], 5)          # 本次续跑完成的切片数
            self.assertEqual(t["lastCompleted"], 10)     # start_index 5 + completed 5
            self.assertEqual(sorted(seen), [5, 6, 7, 8, 9])

    def test_continue_unions_failed_chunks_below_start_index(self):
        """v28.2: 合并 start_index 之前的历史失败切片到续跑目标"""
        import main
        from main import AnalyzeResponse

        seen = []

        async def fake_analyze(req):
            seen.append(req.chunk_index)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "continue",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                    "old_chunk_size": 1000,
                    "failure_indexes": [1, 2, 7],   # 7 已在 [5..] 主目标内，只补 {1,2}
                    "start_index": 5,
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            # 主目标 5 个 + 补跑 start_index 之前的 {1,2} = 7
            self.assertEqual(res.json()["totalChunks"], 7)
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=10)
            t = self.client.get(f"/api/projects/{self.pid}/tasks").json()["tasks"][0]
            self.assertEqual(t["status"], "completed")
            self.assertEqual(t["completed"], 7)
            self.assertEqual(t["lastCompleted"], 12)    # 5 + 7
            self.assertEqual(sorted(seen), [1, 2, 5, 6, 7, 8, 9])

    def test_continue_failure_indexes_remap_to_new_chunk_size(self):
        """v28.2: failure_indexes 按 old_chunk_size remap 到新 chunk_size"""
        import main
        from main import AnalyzeResponse

        seen = []

        async def fake_analyze(req):
            seen.append(req.chunk_index)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            # old=1000, new=500：旧 {0} 覆盖新 {0,1}，且 start_index=2 之前均补跑
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "continue",
                    "chunk_size": 500,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                    "old_chunk_size": 1000,
                    "failure_indexes": [0],
                    "start_index": 2,
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            # 主目标 18 个（new size=500 共 20 个 - start_index 2）+ 补跑 {0,1} = 20
            self.assertEqual(res.json()["totalChunks"], 20)
            task_id = res.json()["taskId"]
            self._wait_terminal(task_id, timeout_s=10)
            self.assertEqual(sorted(seen), list(range(20)))

    # -------- Restart simulation --------

    def test_mark_stale_tasks_interrupted(self):
        import main
        # Insert a fake "running" task directly.
        import task_engine
        conn = main.get_db()
        try:
            conn.execute(
                "INSERT INTO tasks (id, project_id, kind, status, chunk_size, concurrency, "
                "total_chunks, llm_model_id, created_at, updated_at) "
                "VALUES (?, ?, 'analyze', 'running', 1000, 1, 10, 'm1', 't1', 't1')",
                ("task-running", self.pid),
            )
            conn.execute(
                "INSERT INTO tasks (id, project_id, kind, status, chunk_size, concurrency, "
                "total_chunks, llm_model_id, created_at, updated_at) "
                "VALUES (?, ?, 'analyze', 'queued', 1000, 1, 10, 'm1', 't2', 't2')",
                ("task-queued", self.pid),
            )
            conn.execute(
                "INSERT INTO tasks (id, project_id, kind, status, chunk_size, concurrency, "
                "total_chunks, llm_model_id, created_at, updated_at) "
                "VALUES (?, ?, 'analyze', 'paused', 1000, 1, 10, 'm1', 't3', 't3')",
                ("task-paused", self.pid),
            )
            conn.execute(
                "INSERT INTO tasks (id, project_id, kind, status, chunk_size, concurrency, "
                "total_chunks, llm_model_id, created_at, updated_at) "
                "VALUES (?, ?, 'analyze', 'completed', 1000, 1, 10, 'm1', 't4', 't4')",
                ("task-completed", self.pid),
            )
            conn.commit()
        finally:
            conn.close()

        task_engine.mark_stale_tasks_interrupted()

        conn = main.get_db()
        try:
            statuses = {r["id"]: r["status"] for r in conn.execute(
                "SELECT id, status FROM tasks WHERE project_id=?", (self.pid,),
            ).fetchall()}
        finally:
            conn.close()

        self.assertEqual(statuses["task-running"], "interrupted")
        self.assertEqual(statuses["task-queued"], "interrupted")
        self.assertEqual(statuses["task-paused"], "interrupted")
        self.assertEqual(statuses["task-completed"], "completed")  # terminal untouched

    def test_delete_project_cancels_tasks(self):
        import main
        from main import AnalyzeResponse

        # Make text big enough that the task is still active when we delete.
        big_text = _chunk_text(20000, 1000)
        r = _put_text(self.client, self.pid, big_text)
        self.assertEqual(r.status_code, 200, r.text)

        async def fake_analyze(req):
            await asyncio.sleep(0.5)
            return AnalyzeResponse(nodes=[], edges=[])

        with mock.patch.object(main, "_analyze_with_llm", side_effect=fake_analyze):
            res = self.client.post(
                f"/api/projects/{self.pid}/tasks",
                json={
                    "kind": "analyze",
                    "chunk_size": 1000,
                    "concurrency": 1,
                    "llm_model_id": self.llm_id,
                },
            )
            task_id = res.json()["taskId"]
            self._wait_running(task_id, timeout_s=2)
            # Delete project mid-run
            dres = self.client.delete(f"/api/projects/{self.pid}")
            self.assertEqual(dres.status_code, 200, dres.text)
            # Project row + task row gone via FK CASCADE
            got = self.client.get(f"/api/projects/{self.pid}/tasks")
            # Project is gone -> 404 on tasks
            self.assertEqual(got.status_code, 404)


    # -------- v2.7: retry reuses the same task row --------

    def test_retry_failed_chunks_resets_state(self):
        """Retry must reuse the row: reset failure state, keep cumulative
        counters (completed/success_count/last_completed), and resubmit only
        the failed chunks via submit_run_task(retry_indexes=...)."""
        import json
        import main
        import task_engine

        task_id = "task-retry-ok"
        conn = main.get_db()
        try:
            conn.execute(
                """INSERT INTO tasks (
                    id, project_id, kind, status, chunk_size, concurrency,
                    total_chunks, completed, success_count, failed_count,
                    failed_indexes, last_completed, llm_model_id, error,
                    started_at, finished_at, created_at, updated_at
                ) VALUES (?, ?, 'analyze', 'interrupted', 1000, 2,
                    10, 10, 8, 2, ?, 10,
                    ?, 'boom', 't0', 't1', 't0', 't0')""",
                (task_id, self.pid,
                 json.dumps([
                     {"chunkIndex": 3, "message": "boom", "status": 500},
                     {"chunkIndex": 7, "message": "boom2", "status": 500},
                 ]),
                 self.llm_id),
            )
            conn.commit()
        finally:
            conn.close()

        with mock.patch.object(task_engine, "submit_run_task") as submit:
            targets = task_engine.retry_failed_chunks(task_id)

        self.assertEqual(targets, [3, 7])
        submit.assert_called_once()
        kwargs = submit.call_args.kwargs
        self.assertEqual(kwargs["task_id"], task_id)
        self.assertEqual(kwargs["pid"], self.pid)
        self.assertEqual(kwargs["retry_indexes"], [3, 7])

        conn = main.get_db()
        try:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["failed_indexes"], "[]")
        self.assertEqual(row["failed_count"], 0)
        self.assertEqual(row["error"], "")
        self.assertIsNone(row["finished_at"])
        # Preserved cumulative counters
        self.assertEqual(row["completed"], 10)
        self.assertEqual(row["success_count"], 8)
        self.assertEqual(row["last_completed"], 10)

    def test_retry_failed_chunks_running_appends_when_runner_alive(self):
        # v2.7b: running task with alive runner - retry should append to
        # extra_pending (NOT raise), and clear failed_indexes in DB.
        import task_engine
        from unittest import mock as _mock
        runner = _mock.MagicMock()
        runner.extra_pending = []
        with mock.patch.object(task_engine, "RUNNERS", {**task_engine.RUNNERS, "task-x": runner}), \
             mock.patch.object(task_engine, "fetch_task_row", return_value={
                 "status": "running",
                 "failed_indexes": "[{\"chunkIndex\": 3, \"message\": \"x\", \"status\": 500}, {\"chunkIndex\": 7, \"message\": \"y\", \"status\": 500}]",
             }):
            targets = task_engine.retry_failed_chunks("task-x")
        self.assertEqual(targets, [3, 7])
        self.assertEqual(runner.extra_pending, [3, 7])
        # Status must NOT be reset to running when already running; we only
        # cleared failed_indexes/error.

    def test_retry_failed_chunks_paused_auto_resumes_and_appends(self):
        # v2.7b: paused task with alive runner - retry must (a) clear
        # pause_event so the worker resumes and (b) flip status to running
        # and (c) append retry targets to extra_pending.
        import task_engine
        from unittest import mock as _mock
        runner = _mock.MagicMock()
        runner.extra_pending = []
        with mock.patch.object(task_engine, "RUNNERS", {**task_engine.RUNNERS, "task-x": runner}), \
             mock.patch.object(task_engine, "fetch_task_row", return_value={
                 "status": "paused",
                 "failed_indexes": "[{\"chunkIndex\": 5, \"message\": \"x\", \"status\": 500}]",
             }), \
             mock.patch.object(task_engine, "_set_event_threadsafe") as _set, \
             mock.patch.object(task_engine, "update_task_status") as _upd:
            targets = task_engine.retry_failed_chunks("task-x")
        self.assertEqual(targets, [5])
        self.assertEqual(runner.extra_pending, [5])
        _set.assert_called_once()
        _upd.assert_any_call("task-x", "running")

    def test_retry_failed_chunks_rejects_empty_failures(self):
        import task_engine
        with mock.patch.object(
            task_engine, "fetch_task_row",
            return_value={"status": "failed", "failed_indexes": "[]"},
        ):
            with self.assertRaises(ValueError):
                task_engine.retry_failed_chunks("task-x")


    # -------- helpers --------

    def _wait_terminal(self, task_id, timeout_s=10):
        import time as _t
        deadline = _t.time() + timeout_s
        while _t.time() < deadline:
            got = self.client.get(f"/api/projects/{self.pid}/tasks").json()
            for t in got["tasks"]:
                if t["taskId"] == task_id and t["status"] in ("completed", "failed", "cancelled"):
                    return
            _t.sleep(0.05)
        raise AssertionError(f"task {task_id} did not terminate within {timeout_s}s")

    def _wait_running(self, task_id, timeout_s=5):
        """Wait until task reaches running or paused (active state). Returns the status."""
        import time as _t
        deadline = _t.time() + timeout_s
        while _t.time() < deadline:
            got = self.client.get(f"/api/projects/{self.pid}/tasks").json()
            for t in got["tasks"]:
                if t["taskId"] == task_id:
                    s = t["status"]
                    if s in ("running", "paused"):
                        return s
                    if s in ("completed", "failed", "cancelled"):
                        return s
            _t.sleep(0.02)
        raise AssertionError(f"task {task_id} did not start within {timeout_s}s")


if __name__ == "__main__":
    unittest.main()


class FinalizeStatusTest(unittest.TestCase):
    """v2.7 root-cause fix: _finalize must not mark completed unless the task
    is actually fully processed (completed + failed_count >= total_chunks).
    v2.7b: also requires is_full before marking failed - otherwise partial
    failures look terminal and hide the pause/continue buttons in the UI."""

    def _make_runner(self, cancelled=False):
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = cancelled
        runner.extra_pending = []
        # v2.8: must use real int, else auto_restart_count < MAX comparison TypeErrors
        runner.auto_restart_count = 0
        runner.retry_counts = {}
        return runner

    def _call_finalize(self, row):
        import task_engine
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}):
            task_engine._finalize("task-x", self._make_runner(), 0)
        return upd

    def test_finalize_marks_completed_only_when_full(self):
        import task_engine
        row = {"completed": 10, "failed_count": 0, "total_chunks": 10}
        upd = self._call_finalize(row)
        args, kwargs = upd.call_args
        self.assertEqual(args[0], "task-x")
        self.assertEqual(args[1], "completed")
        self.assertIsNotNone(kwargs.get("finished_at"))
        self.assertNotIn("task-x", task_engine.RUNNERS)

    def test_finalize_marks_interrupted_when_not_full(self):
        import task_engine
        # completed=5 + failed=0 < total=10 -> not done, no failures
        row = {"completed": 5, "failed_count": 0, "total_chunks": 10}
        upd = self._call_finalize(row)
        args, kwargs = upd.call_args
        self.assertEqual(args[0], "task-x")
        self.assertEqual(args[1], "interrupted")
        self.assertIsNotNone(kwargs.get("finished_at"))

    def test_finalize_marks_failed_when_full_with_failures(self):
        import task_engine
        # v2.7b: failed only fires when is_full AND failures exist
        # completed+failed (11) >= total (10) AND failed_now>0 -> failed
        row = {"completed": 10, "failed_count": 1, "total_chunks": 10}
        upd = self._call_finalize(row)
        args, kwargs = upd.call_args
        self.assertEqual(args[0], "task-x")
        self.assertEqual(args[1], "failed")
        self.assertIsNotNone(kwargs.get("finished_at"))

    def test_finalize_marks_interrupted_when_partial_with_failures(self):
        import task_engine
        # v2.7b root-cause: partial failures (NOT is_full) must NOT mark failed,
        # otherwise user sees "task stopped just because of failures" misleadingly.
        # completed+failed (310) < total (1594) -> interrupted (可继续)
        row = {"completed": 302, "failed_count": 8, "total_chunks": 1594}
        upd = self._call_finalize(row)
        args, kwargs = upd.call_args
        self.assertEqual(args[0], "task-x")
        self.assertEqual(args[1], "interrupted")
        self.assertIsNotNone(kwargs.get("finished_at"))

    def test_finalize_cancelled_takes_priority(self):
        import task_engine
        runner = self._make_runner(cancelled=True)
        row = {"completed": 5, "failed_count": 0, "total_chunks": 10}
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}):
            task_engine._finalize("task-x", runner, 0)
        args, _ = upd.call_args
        self.assertEqual(args[1], "cancelled")

    def test_finalize_handles_missing_row(self):
        import task_engine
        # fetch_task_row returns None -> fall through to defaults (0/0/0)
        with mock.patch.object(task_engine, "fetch_task_row", return_value=None), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}):
            task_engine._finalize("task-x", self._make_runner(), 0)
        args, _ = upd.call_args
        # 0 + 0 < 0 (total=0) -> not full, not failed, not cancelled -> interrupted
        self.assertEqual(args[1], "interrupted")

    def test_finalize_with_extra_pending_marks_interrupted(self):
        # v2.7b: even when is_full, leftover extra_pending means worker
        # has not finished its job - must mark interrupted (not completed).
        import task_engine
        runner = self._make_runner()
        runner.extra_pending = [3, 7]
        row = {"completed": 10, "failed_count": 0, "total_chunks": 10}
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}):
            task_engine._finalize("task-x", runner, 0)
        args, _ = upd.call_args
        self.assertEqual(args[1], "interrupted")


class AutoRetryTest(unittest.TestCase):
    """v2.8: 系统自动跑完——切片级 transient 自动重试 + 任务级 auto-restart。"""

    def test_transient_status_codes_constant(self):
        import task_engine
        self.assertEqual(task_engine.TRANSIENT_STATUS_CODES, {504, 429, 503})
        self.assertEqual(task_engine.MAX_CHUNK_AUTO_RETRIES, 2)
        self.assertEqual(task_engine.MAX_TASK_AUTO_RESTARTS, 3)

    def test_runner_state_has_retry_and_auto_restart_fields(self):
        import task_engine
        r = task_engine.RunnerState(
            task_id="t1", project_id="p1", concurrency=4, effective_concurrency=4
        )
        self.assertEqual(r.retry_counts, {})
        self.assertEqual(r.auto_restart_count, 0)
        # 增量：模拟自动重试计数
        r.retry_counts[5] = 1
        r.auto_restart_count = 2
        self.assertEqual(r.retry_counts[5], 1)
        self.assertEqual(r.auto_restart_count, 2)

    def test_finalize_auto_restarts_when_failed_with_failures(self):
        """任务级 auto-restart：failed + 有 failed_indexes + 预算内 → 提交 retry_indexes。"""
        import task_engine
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = False
        runner.extra_pending = []
        runner.retry_counts = {}
        runner.auto_restart_count = 0
        row = {
            "project_id": "p1",
            "completed": 10,
            "failed_count": 2,
            "total_chunks": 10,
            "failed_indexes": json.dumps([
                {"chunkIndex": 3, "message": "timeout", "status": 504},
                {"chunkIndex": 7, "message": "timeout", "status": 504},
            ]),
            "kind": "analyze",
            "chunk_size": 5000,
            "concurrency": 4,
            "llm_model_id": "llm_x",
            "system_prompt": "",
            "model_name": "deepseek",
            "chapter_from": "",
            "chapter_to": "",
        }
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd_status, \
             mock.patch.object(task_engine, "RUNNERS", {}), \
             mock.patch.object(task_engine, "submit_run_task") as submit, \
             mock.patch.object(task_engine, "import_module", side_effect=ImportError) if False else mock.MagicMock():
            # patch _project_text_or_404 / _detect_chapter_ranges via main module
            with mock.patch("main.get_db") as get_db, \
                 mock.patch("main._project_text_or_404", return_value="text"), \
                 mock.patch("main._detect_chapter_ranges", return_value=[]):
                get_db.return_value = mock.MagicMock()
                task_engine._finalize("task-x", runner, 2)
        # 关键断言：submit_run_task 被调用，retry_indexes = [3, 7]
        self.assertEqual(submit.call_count, 1)
        kwargs = submit.call_args.kwargs
        self.assertEqual(kwargs["retry_indexes"], [3, 7])
        self.assertEqual(kwargs["chunk_size"], 5000)
        self.assertEqual(kwargs["concurrency"], 4)
        # auto_restart_count 递增到 1
        self.assertEqual(runner.auto_restart_count, 1)
        # retry_counts 重置
        self.assertEqual(runner.retry_counts, {})
        # status 被改回 running（不判 failed）
        status_calls = [c.args[1] for c in upd_status.call_args_list if len(c.args) > 1]
        self.assertIn("running", status_calls)
        # failed 没有 update（auto-restart 不走 failed 收尾）
        self.assertNotIn("failed", status_calls)

    def test_finalize_no_auto_restart_when_cancelled(self):
        """用户主动取消时不 auto-restart。"""
        import task_engine
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = True
        runner.extra_pending = []
        runner.retry_counts = {}
        runner.auto_restart_count = 0
        row = {
            "project_id": "p1",
            "completed": 10,
            "failed_count": 2,
            "total_chunks": 10,
            "failed_indexes": json.dumps([{"chunkIndex": 3, "message": "x", "status": 504}]),
        }
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}), \
             mock.patch.object(task_engine, "submit_run_task") as submit:
            task_engine._finalize("task-x", runner, 2)
        self.assertEqual(submit.call_count, 0)
        # status=cancelled
        last_call = upd.call_args
        self.assertEqual(last_call.args[1], "cancelled")

    def test_finalize_no_auto_restart_when_budget_exhausted(self):
        """auto_restart_count 已达上限 → 不再重启，正常判 failed。"""
        import task_engine
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = False
        runner.extra_pending = []
        runner.retry_counts = {}
        runner.auto_restart_count = task_engine.MAX_TASK_AUTO_RESTARTS  # 已达上限
        row = {
            "project_id": "p1",
            "completed": 10,
            "failed_count": 2,
            "total_chunks": 10,
            "failed_indexes": json.dumps([{"chunkIndex": 3, "message": "x", "status": 504}]),
        }
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}), \
             mock.patch.object(task_engine, "submit_run_task") as submit:
            task_engine._finalize("task-x", runner, 2)
        self.assertEqual(submit.call_count, 0)
        last_call = upd.call_args
        self.assertEqual(last_call.args[1], "failed")

    def test_finalize_no_auto_restart_when_completed(self):
        """全部成功（status=completed）时不需要重启。"""
        import task_engine
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = False
        runner.extra_pending = []
        runner.retry_counts = {}
        runner.auto_restart_count = 0
        row = {
            "project_id": "p1",
            "completed": 10,
            "failed_count": 0,
            "total_chunks": 10,
            "failed_indexes": "[]",
        }
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status") as upd, \
             mock.patch.object(task_engine, "RUNNERS", {}), \
             mock.patch.object(task_engine, "submit_run_task") as submit:
            task_engine._finalize("task-x", runner, 0)
        self.assertEqual(submit.call_count, 0)
        self.assertEqual(upd.call_args.args[1], "completed")

    def test_finalize_auto_restart_dedups_failed_indexes(self):
        """failed_indexes 去重后取 union（重复 chunkIndex 不重复处理）。"""
        import task_engine
        runner = mock.MagicMock()
        runner.cancel_event.is_set.return_value = False
        runner.extra_pending = []
        runner.retry_counts = {}
        runner.auto_restart_count = 0
        row = {
            "project_id": "p1",
            "completed": 10,
            "failed_count": 3,
            "total_chunks": 10,
            "failed_indexes": json.dumps([
                {"chunkIndex": 3, "message": "x", "status": 504},
                {"chunkIndex": 3, "message": "x", "status": 504},  # 重复
                {"chunkIndex": 7, "message": "x", "status": 504},
            ]),
            "kind": "analyze",
            "chunk_size": 5000,
            "concurrency": 4,
            "llm_model_id": "llm_x",
            "system_prompt": "",
            "model_name": "deepseek",
            "chapter_from": "",
            "chapter_to": "",
        }
        with mock.patch.object(task_engine, "fetch_task_row", return_value=row), \
             mock.patch.object(task_engine, "update_task_status"), \
             mock.patch.object(task_engine, "RUNNERS", {}), \
             mock.patch.object(task_engine, "submit_run_task") as submit:
            with mock.patch("main.get_db") as get_db, \
                 mock.patch("main._project_text_or_404", return_value="text"), \
                 mock.patch("main._detect_chapter_ranges", return_value=[]):
                get_db.return_value = mock.MagicMock()
                task_engine._finalize("task-x", runner, 3)
        self.assertEqual(submit.call_count, 1)
        # 去重：retry_indexes = [3, 7]
        self.assertEqual(submit.call_args.kwargs["retry_indexes"], [3, 7])
