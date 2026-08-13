"""Backend analysis task engine.

Single-process design with a dedicated background asyncio loop so the worker
pool keeps running across HTTP request lifetimes (the request event loop used
by FastAPI / Starlette / TestClient is torn down when the request returns;
long-running tasks scheduled there get cancelled).

Public surface (called from main.py):
  - init_tasks_schema(conn)             # CREATE TABLE tasks
  - mark_stale_tasks_interrupted()      # boot hook
  - cancel_tasks_for_project(pid)       # delete-project hook
  - submit_run_task(...)                # schedule run_task on background loop
  - fetch_task_row / list_tasks_for_project / update_task_progress /
    update_task_status
  - pause_task / resume_task / cancel_task / set_task_concurrency
  - new_task_id / now_iso / remap_indexes

Concurrency contract:
  Effective concurrency = min(task_concurrency, global LLM gate).
  Three consecutive 429/503 -> degraded=True, effective=1 (permanent for that
  task). Recovery only on a fresh task.

This module never imports main at import time; it imports main lazily inside
functions so unit tests can monkeypatch main._analyze_with_llm.
"""

import asyncio
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


# -------- Constants --------

RATE_LIMIT_WINDOW = 3
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 8

# v2.8: 自动重试预算——切片级（worker 内 transient 重试）+ 任务级（_finalize 重启）
MAX_CHUNK_AUTO_RETRIES = 2  # 单切片 transient 错误（504/429/503）自动重试次数
MAX_TASK_AUTO_RESTARTS = 3  # 任务级 auto-restart 轮数上限（failed → 自动 retry_failed_chunks）
TRANSIENT_STATUS_CODES = {504, 429, 503}  # 视为可重试的瞬时错误

STATUS_TERMINAL = {"completed", "failed", "cancelled"}
STATUS_ACTIVE = {"queued", "running", "paused"}


# -------- Background asyncio loop --------

class BackgroundLoop:
    """A dedicated asyncio loop running in its own daemon thread.

    Tasks scheduled here survive across HTTP requests; TestClient cancels
    pending tasks scheduled on the request loop when the response returns.
    """

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(
            target=self._run, name="task-engine-loop", daemon=True,
        )
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            self.loop.close()

    def submit(self, coro):
        """Schedule a coroutine on the background loop and return a Future."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


# Singleton background loop. Initialised on first import.
_BG_LOOP: Optional[BackgroundLoop] = None
_BG_LOCK = threading.Lock()


def get_background_loop() -> BackgroundLoop:
    global _BG_LOOP
    if _BG_LOOP is None:
        with _BG_LOCK:
            if _BG_LOOP is None:
                _BG_LOOP = BackgroundLoop()
    return _BG_LOOP


def shutdown_background_loop():
    """Stop the background loop (for tests / shutdown)."""
    global _BG_LOOP
    if _BG_LOOP is not None:
        _BG_LOOP.loop.call_soon_threadsafe(_BG_LOOP.loop.stop)
        _BG_LOOP = None


# -------- Runner state --------

@dataclass
class RunnerState:
    task_id: str
    project_id: str
    concurrency: int
    effective_concurrency: int
    degraded: bool = False
    rate_limit_count: int = 0
    pause_event: asyncio.Event = field(default=None)
    cancel_event: asyncio.Event = field(default=None)
    loop: Any = field(default=None)  # background asyncio loop for thread-safe ops
    active_workers: int = 0
    asyncio_task: Optional[Any] = None  # concurrent.futures.Future from bg loop
    extra_pending: list = field(default_factory=list)  # v2.7b: retry-in-flight chunks queued by retry_failed_chunks
    retry_counts: dict = field(default_factory=dict)  # v2.8: chunkIndex -> worker 内 transient 自动重试次数
    auto_restart_count: int = 0  # v2.8: 任务级 auto-restart 轮数（_finalize 触发）

    def __post_init__(self):
        # Events must be created on the background loop.
        bg = get_background_loop()
        self.loop = bg.loop
        fut1 = asyncio.run_coroutine_threadsafe(_make_event(), bg.loop)
        fut2 = asyncio.run_coroutine_threadsafe(_make_event(), bg.loop)
        self.pause_event = fut1.result(timeout=5)
        self.cancel_event = fut2.result(timeout=5)
        self.pause_event.set()


async def _make_event() -> asyncio.Event:
    return asyncio.Event()


# task_id -> RunnerState
RUNNERS: dict = {}


def new_task_id() -> str:
    return "task_" + secrets.token_urlsafe(12)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def remap_indexes(old_indexes, old_size, new_size):
    """Python port of JS remapFailureIndexes."""
    if not isinstance(old_indexes, (list, tuple)):
        return []
    if not isinstance(old_size, (int, float)) or old_size <= 0:
        return []
    if not isinstance(new_size, (int, float)) or new_size <= 0:
        return []
    out = set()
    for raw in old_indexes:
        if not isinstance(raw, (int, float)) or raw < 0:
            continue
        i = int(raw)
        f = int(i * old_size // new_size)
        t = int(((i + 1) * old_size - 1) // new_size)
        if t < f:
            t = f
        for j in range(f, t + 1):
            out.add(j)
    return sorted(out)


def init_tasks_schema(conn):
    """Create tasks table + index. Called from init_db()."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            chunk_size INTEGER NOT NULL,
            concurrency INTEGER NOT NULL,
            total_chunks INTEGER NOT NULL,
            completed INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            failed_indexes TEXT NOT NULL DEFAULT '[]',
            last_completed INTEGER NOT NULL DEFAULT 0,
            chapter_from TEXT NOT NULL DEFAULT '',
            chapter_to TEXT NOT NULL DEFAULT '',
            llm_model_id TEXT NOT NULL,
            system_prompt TEXT NOT NULL DEFAULT '',
            model_name TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            rate_limit_count INTEGER NOT NULL DEFAULT 0,
            degraded INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, status)")


def mark_stale_tasks_interrupted():
    """Backend boot: queued/running/paused -> interrupted.
    Task 12: also marks stale analysis_jobs as failed."""
    import main
    conn = main.get_db()
    try:
        conn.execute(
            "UPDATE tasks SET status='interrupted', updated_at=? "
            "WHERE status IN ('queued','running','paused')",
            (now_iso(),),
        )
        # Task 12: also mark stale analysis_jobs
        try:
            conn.execute(
                "UPDATE analysis_jobs SET status='failed', error_message='interrupted by restart', updated_at=? "
                "WHERE status IN ('queued','running','pausing','paused')",
                (now_iso(),),
            )
        except Exception:
            pass  # analysis_jobs table may not exist
        conn.commit()
    finally:
        conn.close()


# -------- DB helpers --------

def fetch_task_row(task_id):
    import main
    conn = main.get_db()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_task_progress(task_id, completed, success_count, failed_count,
                         failed_indexes, rate_limit_count=None, degraded=None,
                         last_completed=None):
    import main
    conn = main.get_db()
    try:
        sets = ["completed=?", "success_count=?", "failed_count=?",
                "failed_indexes=?", "last_completed=?", "updated_at=?"]
        params = [completed, success_count, failed_count,
                  json.dumps(list(failed_indexes), ensure_ascii=False),
                  completed if last_completed is None else last_completed,
                  now_iso()]
        if rate_limit_count is not None:
            sets.append("rate_limit_count=?")
            params.append(rate_limit_count)
        if degraded is not None:
            sets.append("degraded=?")
            params.append(1 if degraded else 0)
        params.append(task_id)
        conn.execute(
            f"UPDATE tasks SET {', '.join(sets)} WHERE id=?",
            params,
        )
        # Task 12: also update analysis_jobs.completed_chunks
        try:
            row_db = conn.execute(
                "SELECT project_id FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row_db:
                conn.execute(
                    """UPDATE analysis_jobs SET completed_chunks=?, updated_at=?
                       WHERE project_id=? AND status='running'
                       ORDER BY created_at DESC LIMIT 1""",
                    (completed, now_iso(), row_db["project_id"]),
                )
        except Exception:
            pass  # analysis_jobs table may not exist yet
        conn.commit()
    finally:
        conn.close()


def update_task_status(task_id, status, started_at=None, finished_at=None, error=None):
    import main
    conn = main.get_db()
    try:
        sets = ["status=?", "updated_at=?"]
        params = [status, now_iso()]
        if started_at is not None:
            sets.append("started_at=?")
            params.append(started_at)
        if finished_at is not None:
            sets.append("finished_at=?")
            params.append(finished_at)
        if error is not None:
            sets.append("error=?")
            params.append(error[:500])
        params.append(task_id)
        conn.execute(
            f"UPDATE tasks SET {', '.join(sets)} WHERE id=?",
            params,
        )
        conn.commit()
    finally:
        conn.close()


def list_tasks_for_project(pid):
    """List all tasks for a project."""
    import main
    conn = main.get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE project_id=? ORDER BY created_at DESC",
            (pid,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# -------- Worker pool (runs on background loop) --------

async def run_task(task_id, pid, kind, chunk_size, concurrency,
                   llm_model_id, system_prompt, model_name,
                   chapter_from, chapter_to,
                   total_chunks, chunk_indexes, project_text, ranges,
                   start_index=0, retry_remapped=None, retry_indexes=None,
                   extra_indexes=None,
                   llm_request_timeout=None):
    """Drive a worker pool over chunk_indexes for the given task.

    Designed to run on the background loop so HTTP request lifecycle doesn't
    cancel us. Uses a single deque (no asyncio.Queue) guarded by a lock to
    avoid consumer races when concurrency is high.
    """
    import main
    AnalyzeRequest = main.AnalyzeRequest
    _analyze_with_llm = main._analyze_with_llm
    _get_chapter_for_chunk = main._get_chapter_for_chunk
    if llm_request_timeout is None:
        llm_request_timeout = main.LLM_REQUEST_TIMEOUT

    runner = RUNNERS.get(task_id)
    if not runner:
        return

    if retry_indexes is not None:
        targets = sorted(set(retry_indexes))
    elif kind == "retry" and isinstance(retry_remapped, (list, tuple)):
        targets = list(retry_remapped)
    else:
        targets = list(chunk_indexes[start_index:])
    if extra_indexes:
        # v28.2: 续跑额外目标（start_index 之前的历史失败切片）与主目标合并
        targets = sorted(set(targets) | set(extra_indexes))

    update_task_status(task_id, "running", started_at=now_iso())

    if retry_indexes is not None:
        # v2.7: retry reuses the same task row - continue from the preserved
        # counters so completed/success_count stay cumulative across attempts.
        prior = fetch_task_row(task_id) or {}
        completed_box = [max(int(prior.get("completed", 0) or 0) - len(targets), 0)]
        success_box = [int(prior.get("success_count", 0) or 0)]
        fail_box = [0]
    else:
        # v28.2: 续跑新行 completed 从 0 起算（last_completed=completed），
        # start_index 之前的不计入，避免续跑后进度倒退（如 1594/1292）
        completed_box = [0]
        success_box = [0]
        fail_box = [0]
    failed_indexes: list = []  # v28: list of {chunkIndex, message, status} dicts (was list of ints)
    persist_helper = _persist_result_helper()

    # Shared work queue: deque + lock (simpler & safer than asyncio.Queue
    # when the consumer is mid-await).
    from collections import deque
    work_lock = asyncio.Lock()
    work_deque = deque(targets)
    work_done = [False]  # set when deque empties

    async def acquire_slot():
        while not runner.cancel_event.is_set():
            if runner.active_workers < runner.effective_concurrency:
                runner.active_workers += 1
                return True
            try:
                await asyncio.wait_for(runner.cancel_event.wait(), timeout=0.05)
            except asyncio.TimeoutError:
                pass
        return False

    async def release_slot():
        if runner.active_workers > 0:
            runner.active_workers -= 1

    async def worker(worker_id):
        try:
            while True:
                if runner.cancel_event.is_set():
                    return
                await runner.pause_event.wait()
                if not await acquire_slot():
                    return
                idx = None
                try:
                    async with work_lock:
                        if work_deque:
                            idx = work_deque.popleft()
                        elif runner.extra_pending:
                            idx = runner.extra_pending.pop(0)
                    if idx is None:
                        return
                    # v2.8: worker 内 transient 自动重试开关
                    should_count = [True]  # mutable: 透传到 finally
                    try:
                        chunk_text = project_text[idx * chunk_size : (idx + 1) * chunk_size]
                        chapter = _get_chapter_for_chunk(idx, chunk_size, ranges) or ""
                        result = await _process_chunk(
                            AnalyzeRequest,
                            _analyze_with_llm,
                            idx, chunk_size, chunk_text, chapter,
                            llm_model_id, system_prompt,
                            llm_request_timeout,
                        )
                        if result["ok"]:
                            try:
                                persist_helper(pid, result["response"], chapter)
                                success_box[0] += 1
                            except Exception as e:
                                failed_indexes.append({
                                    "chunkIndex": idx,
                                    "message": f"persist failed: {type(e).__name__}: {str(e)[:280]}",
                                    "status": 0,
                                })
                                fail_box[0] += 1
                                print(f"warn: task {task_id} persist failed for chunk {idx}: {e}", flush=True)
                        else:
                            sc = result.get("status_code") or 0
                            # v2.8: 瞬时错误（504/429/503）自动重试，预算内透明 requeue
                            if sc in TRANSIENT_STATUS_CODES:
                                current = runner.retry_counts.get(idx, 0)
                                if current < MAX_CHUNK_AUTO_RETRIES:
                                    runner.retry_counts[idx] = current + 1
                                    async with work_lock:
                                        work_deque.append(idx)
                                    should_count[0] = False
                                    print(f"warn: task {task_id} chunk {idx} transient retry {current + 1}/{MAX_CHUNK_AUTO_RETRIES} (status={sc})", flush=True)
                                else:
                                    # 重试用尽，记为最终失败
                                    failed_indexes.append({
                                        "chunkIndex": idx,
                                        "message": (str(result.get("message") or "")[:300] or f"HTTP {sc}") + f"（已自动重试 {current} 次）",
                                        "status": sc,
                                    })
                                    fail_box[0] += 1
                            else:
                                # 非瞬时错误：直接记失败
                                failed_indexes.append({
                                    "chunkIndex": idx,
                                    "message": str(result.get("message") or "")[:300] or f"HTTP {result.get('status_code') or '?'}",
                                    "status": result.get("status_code") or 0,
                                })
                                fail_box[0] += 1
                            if sc in (429, 503):
                                runner.rate_limit_count += 1
                                if runner.rate_limit_count >= RATE_LIMIT_WINDOW and not runner.degraded:
                                    runner.degraded = True
                                    runner.effective_concurrency = MIN_CONCURRENCY
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        failed_indexes.append({
                            "chunkIndex": idx,
                            "message": f"{type(e).__name__}: {str(e)[:280]}",
                            "status": 0,
                        })
                        fail_box[0] += 1
                        print(f"warn: task {task_id} chunk {idx} error: {e!r}", flush=True)
                    finally:
                        # v2.8: transient 自动重试时不计数、不写 DB（透明重试）
                        if should_count[0]:
                            completed_box[0] += 1
                            update_task_progress(
                                task_id,
                                completed_box[0],
                                success_box[0],
                                fail_box[0],
                                failed_indexes,
                                rate_limit_count=runner.rate_limit_count,
                                degraded=runner.degraded,
                                last_completed=start_index + completed_box[0],
                            )
                finally:
                    await release_slot()
        except asyncio.CancelledError:
            # External cancellation (e.g. cancel_task); let it bubble.
            raise

    initial_workers = min(max(concurrency, 1), max(len(targets), 1)) if targets else 0
    if initial_workers == 0:
        _finalize(task_id, runner, fail_box[0])
        return

    runner.active_workers = 0
    worker_tasks = [asyncio.create_task(worker(i)) for i in range(initial_workers)]
    try:
        await asyncio.gather(*worker_tasks, return_exceptions=True)
    finally:
        _finalize(task_id, runner, fail_box[0])


def _finalize(task_id, runner, failed_count):
    if runner is None:
        return
    row = fetch_task_row(task_id) or {}
    completed_now = int(row.get("completed") or 0)
    failed_now = int(row.get("failed_count") or 0)
    total = int(row.get("total_chunks") or 0)
    is_full = total > 0 and (completed_now + failed_now >= total)
    has_extra = bool(runner.extra_pending)
    if runner.cancel_event.is_set():
        status = "cancelled"
    elif is_full and failed_now > 0:
        # v2.7b: 仅在"全部跑完且有失败"时才判 failed。
        # 之前"任何失败就 failed"会让未跑完的任务被误判为终态，
        # 用户看到的"有失败就停了"实际是 _finalize 提前收尾造成的。
        status = "failed"
    elif is_full and not has_extra:
        status = "completed"
    else:
        # 未跑完（completed+failed_count < total）或还有 extra_pending 待消化 → interrupted
        # 用户视角：可继续 / 续跑失败切片
        status = "interrupted"
    
    # v2.8: 任务级 auto-restart——failed 时自动用 failed_indexes 重新跑
    # 用户目标"系统自动跑完"：瞬时失败自动扛，persistent 失败重试到上限才放手
    if status == "failed" and failed_now > 0 and runner.auto_restart_count < MAX_TASK_AUTO_RESTARTS:
        try:
            failed_indexes_raw = json.loads(row.get("failed_indexes") or "[]")
        except (TypeError, ValueError):
            failed_indexes_raw = []
        retry_targets = sorted({
            item["chunkIndex"] for item in failed_indexes_raw
            if isinstance(item, dict) and "chunkIndex" in item
        })
        if retry_targets:
            # 重置 DB 失败态、保留累计进度
            try:
                import main as _main
                conn = _main.get_db()
                try:
                    conn.execute(
                        "UPDATE tasks SET failed_indexes='[]', failed_count=0, error='', updated_at=? WHERE id=?",
                        (now_iso(), task_id),
                    )
                    conn.commit()
                finally:
                    conn.close()
                # 重置 retry_counts（worker 内 transient 重试预算）
                runner.retry_counts = {}
                runner.auto_restart_count += 1
                update_task_status(task_id, "running")
                # 重读 project_text / ranges
                project_text = _main._project_text_or_404(row["project_id"])
                ranges = _main._detect_chapter_ranges(project_text)
                print(f"info: task {task_id} auto-restart {runner.auto_restart_count}/{MAX_TASK_AUTO_RESTARTS}, retrying {len(retry_targets)} failed chunks", flush=True)
                # 复用同一 RunnerState，新提交 run_task（仅跑失败切片）
                submit_run_task(
                    task_id=task_id,
                    pid=row["project_id"],
                    kind=row["kind"],
                    chunk_size=row["chunk_size"],
                    concurrency=row["concurrency"],
                    llm_model_id=row["llm_model_id"],
                    system_prompt=row["system_prompt"] or "",
                    model_name=row["model_name"] or "",
                    chapter_from=row["chapter_from"] or "",
                    chapter_to=row["chapter_to"] or "",
                    total_chunks=row["total_chunks"],
                    chunk_indexes=list(range(row["total_chunks"])),
                    project_text=project_text,
                    ranges=ranges,
                    retry_indexes=retry_targets,
                )
                return  # 不判终态，保留 RUNNERS
            except Exception as e:
                print(f"warn: task {task_id} auto-restart failed: {e!r}", flush=True)
                # 走正常 finalize 收尾
    
    update_task_status(task_id, status, finished_at=now_iso())

    # Task 12: update analysis_jobs to reflect final status
    try:
        import main
        conn = main.get_db()
        try:
            row_db = conn.execute(
                "SELECT project_id FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row_db:
                # Map task status to job status
                job_status_map = {
                    "completed": "succeeded",
                    "failed": "failed",
                    "cancelled": "cancelled",
                    "interrupted": "failed",
                }
                job_status = job_status_map.get(status, status)
                now = now_iso()
                conn.execute(
                    """UPDATE analysis_jobs SET status=?, finished_at=?, updated_at=?
                       WHERE project_id=? AND status='running'
                       ORDER BY created_at DESC LIMIT 1""",
                    (job_status, now, now, row_db["project_id"]),
                )
                conn.commit()
        finally:
            conn.close()
    except Exception as e:
        print(f"warn: _finalize analysis_jobs update failed: {e}", flush=True)

    RUNNERS.pop(task_id, None)


async def _process_chunk(AnalyzeRequestCls, _analyze_with_llm,
                         idx, chunk_size, chunk_text, chapter,
                         llm_model_id, system_prompt, llm_request_timeout):
    """Slice text, call _analyze_with_llm. Return {ok, response, status_code}."""
    if not chunk_text:
        return {"ok": True, "response": None, "status_code": 200}
    prefix = f"[current chapter:{chapter}]" if chapter else "[current chapter:unknown]"
    sliced = f"{prefix}\n{chunk_text}"
    req = AnalyzeRequestCls(
        model_id=llm_model_id,
        system_prompt=system_prompt,
        text=sliced,
        chunk_index=idx,
        chunk_size=chunk_size,
        chunk_chapter=chapter,
    )
    try:
        resp = await asyncio.wait_for(_analyze_with_llm(req), timeout=llm_request_timeout)
        return {"ok": True, "response": resp, "status_code": 200}
    except asyncio.TimeoutError:
        return {"ok": False, "response": None, "status_code": 504, "message": "timeout"}
    except Exception as e:
        sc = getattr(e, "status_code", None)
        code = int(sc) if isinstance(sc, int) else 0
        if not code:
            name = type(e).__name__
            if name == "RateLimitError":
                code = 429
            elif name in ("InternalServerError", "APIConnectionError"):
                code = 503
        msg = ""
        try:
            detail = getattr(e, "detail", None)
            if isinstance(detail, dict):
                msg = str(detail.get("message") or detail.get("error") or "")[:300]
            elif detail is not None:
                msg = str(detail)[:300]
            else:
                msg = str(e)[:300]
        except Exception:
            msg = str(e)[:300]
        # v28.1 兜底：message 绝不允许空串或字面 "None"，保证可分析
        if not msg or msg == "None":
            msg = str(e)[:300]
        print(f"warn: chunk {idx} failed: status={code or 500} msg={msg!r} err={e!r}", flush=True)
        return {"ok": False, "response": None, "status_code": code or 500, "message": msg}


def _persist_result_helper():
    """Closure that writes nodes/edges into the DB."""
    import main

    def _persist(pid, data, fallback_chapter):
        if data is None:
            return
        nodes = getattr(data, "nodes", None) or []
        edges = getattr(data, "edges", None) or []
        if not nodes and not edges:
            return
        conn = main.get_db()
        try:
            node_id_map = {}
            label_of = {}
            for n in nodes:
                node_id = n.id.strip()
                label = n.label.strip()
                sect = (n.sect or "unknown").strip()
                chapter = (n.chapter or "").strip() or fallback_chapter
                existing = conn.execute(
                    "SELECT id, sect, chapter FROM nodes WHERE project_id=? AND label=?",
                    (pid, label),
                ).fetchone()
                if existing:
                    final_id = existing["id"]
                    node_id_map[node_id] = final_id
                    if sect and sect != "unknown" and (not existing["sect"] or existing["sect"] == "unknown"):
                        conn.execute(
                            "UPDATE nodes SET sect=? WHERE id=? AND project_id=?",
                            (sect, final_id, pid),
                        )
                    if chapter and not existing["chapter"]:
                        conn.execute(
                            "UPDATE nodes SET chapter=? WHERE id=? AND project_id=?",
                            (chapter, final_id, pid),
                        )
                else:
                    final_id = node_id
                    node_id_map[node_id] = final_id
                    conn.execute(
                        "INSERT OR IGNORE INTO nodes (id, label, sect, project_id, chapter) VALUES (?,?,?,?,?)",
                        (final_id, label, sect, pid, chapter),
                    )
                label_of[final_id] = label
            for e in edges:
                source = node_id_map.get(e.source.strip(), e.source.strip())
                target = node_id_map.get(e.target.strip(), e.target.strip())
                label = (e.label or "related").strip()
                edge_chapter = (e.chapter or "").strip() or fallback_chapter
                if source == target:
                    continue
                for nid in (source, target):
                    if nid not in label_of:
                        row = conn.execute(
                            "SELECT label FROM nodes WHERE project_id=? AND id=?", (pid, nid),
                        ).fetchone()
                        if row:
                            label_of[nid] = row["label"]
                existing = conn.execute(
                    "SELECT id, label, chapter FROM edges "
                    "WHERE project_id=? AND ((source=? AND target=?) OR (source=? AND target=?)) "
                    "ORDER BY rowid LIMIT 1",
                    (pid, source, target, target, source),
                ).fetchone()
                if existing:
                    updates = ["occurrence = occurrence + 1"]
                    params = []
                    if edge_chapter and not existing["chapter"]:
                        updates.append("chapter = ?")
                        params.append(edge_chapter)
                    existing_labels = [x.strip() for x in existing["label"].split(" -> ")]
                    if label not in existing_labels:
                        new_label = existing["label"] + " -> " + label
                        updates.append("label = ?")
                        params.append(new_label)
                    params.append(existing["id"])
                    conn.execute(
                        f"UPDATE edges SET {', '.join(updates)} WHERE id=?",
                        params,
                    )
                else:
                    src, tgt = main._canonical_direction(source, target, label_of)
                    eid = f"edge_{secrets.token_hex(8)}"
                    conn.execute(
                        "INSERT INTO edges (id, source, target, label, project_id, chapter, occurrence) VALUES (?,?,?,?,?,?,?)",
                        (eid, src, tgt, label, pid, edge_chapter, 1),
                    )
            conn.commit()
        finally:
            conn.close()

    return _persist


# -------- Action helpers (called from sync HTTP handlers) --------

def _set_event_threadsafe(loop, event: asyncio.Event):
    """Set an asyncio.Event from any thread, safely."""
    if loop is None or event is None:
        return
    loop.call_soon_threadsafe(event.set)


def _clear_event_threadsafe(loop, event: asyncio.Event):
    if loop is None or event is None:
        return
    loop.call_soon_threadsafe(event.clear)


def submit_run_task(**kwargs):
    """Schedule run_task on the background loop; returns the Future.

    Task 12: also updates analysis_jobs status to 'running' when the task starts,
    and creates chunk records. Delegates to job_runner for job claiming when available.
    """
    task_id = kwargs.get("task_id")
    pid = kwargs.get("pid")
    total_chunks = kwargs.get("total_chunks") or len(kwargs.get("chunk_indexes") or [])

    # Task 12: update the analysis_jobs record to running
    try:
        import main
        conn = main.get_db()
        try:
            # Find the latest queued job for this project
            row = conn.execute(
                "SELECT id FROM analysis_jobs WHERE project_id=? AND status='queued' "
                "ORDER BY created_at DESC LIMIT 1",
                (pid,),
            ).fetchone()
            if row:
                now = now_iso()
                conn.execute(
                    "UPDATE analysis_jobs SET status='running', started_at=?, updated_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
                conn.commit()
        finally:
            conn.close()
    except Exception as e:
        print(f"warn: submit_run_task analysis_jobs update failed: {e}", flush=True)

    bg = get_background_loop()
    coro = run_task(**kwargs)
    return bg.submit(coro)


def retry_failed_chunks(task_id):
    """v2.7: retry reuses the same task row instead of INSERTing a new one.

    Only allowed when the task is retryable ({failed, interrupted}) with a
    non-empty failed_indexes. Resets the failure state on the existing row
    (failed_indexes/failed_count/status/started_at/finished_at/error) while
    keeping completed/success_count/last_completed, then resubmits only the
    failed chunks via submit_run_task(retry_indexes=...).
    Returns the sorted retry target chunk indexes.
    """
    import main
    row = fetch_task_row(task_id)
    if not row:
        raise KeyError(task_id)
    if row["status"] not in ("running", "paused", "failed", "interrupted"):
        raise ValueError("task not in retryable state")
    try:
        failed_indexes = json.loads(row["failed_indexes"] or "[]")
    except (TypeError, ValueError):
        failed_indexes = []
    if not isinstance(failed_indexes, list) or not failed_indexes:
        raise ValueError("no failed chunks")
    retry_targets = sorted({
        item["chunkIndex"] for item in failed_indexes
        if isinstance(item, dict) and "chunkIndex" in item
    })
    if not retry_targets:
        raise ValueError("no failed chunks")

    runner = RUNNERS.get(task_id)
    if runner is not None:
        # v2.7b: running/paused - append to in-flight worker queue. Do not
        # rebuild RunnerState. Auto-resume paused tasks so retry starts
        # processing without a second click.
        if row["status"] == "paused":
            _set_event_threadsafe(runner.loop, runner.pause_event)
            update_task_status(task_id, "running")
        runner.extra_pending.extend(retry_targets)
        conn = main.get_db()
        try:
            conn.execute(
                "UPDATE tasks SET failed_indexes='[]', failed_count=0, error='', updated_at=? WHERE id=?",
                (now_iso(), task_id),
            )
            conn.commit()
        finally:
            conn.close()
        return retry_targets

    # failed/interrupted (RUNNERS absent): re-submit a fresh worker pool.
    project_text = main._project_text_or_404(row["project_id"])
    ranges = main._detect_chapter_ranges(project_text)

    conn = main.get_db()
    try:
        conn.execute(
            "UPDATE tasks SET failed_indexes='[]', failed_count=0, status='running', "
            "started_at=?, finished_at=NULL, error='', updated_at=? WHERE id=?",
            (now_iso(), now_iso(), task_id),
        )
        conn.commit()
    finally:
        conn.close()

    runner = RunnerState(
        task_id=task_id,
        project_id=row["project_id"],
        concurrency=row["concurrency"],
        effective_concurrency=row["concurrency"],
    )
    RUNNERS[task_id] = runner
    runner.asyncio_task = submit_run_task(
        task_id=task_id,
        pid=row["project_id"],
        kind=row["kind"],
        chunk_size=row["chunk_size"],
        concurrency=row["concurrency"],
        llm_model_id=row["llm_model_id"],
        system_prompt=row["system_prompt"] or "",
        model_name=row["model_name"] or "",
        chapter_from=row["chapter_from"] or "",
        chapter_to=row["chapter_to"] or "",
        total_chunks=row["total_chunks"],
        chunk_indexes=list(range(row["total_chunks"])),
        project_text=project_text,
        ranges=ranges,
        retry_indexes=retry_targets,
    )
    return retry_targets


def pause_task(task_id):
    runner = RUNNERS.get(task_id)
    row = fetch_task_row(task_id)
    if not row:
        return False
    if row["status"] not in STATUS_ACTIVE:
        return False
    if runner:
        _clear_event_threadsafe(runner.loop, runner.pause_event)
    update_task_status(task_id, "paused")
    return True


def resume_task(task_id):
    runner = RUNNERS.get(task_id)
    row = fetch_task_row(task_id)
    if not row:
        return False
    if row["status"] != "paused":
        return False
    if runner:
        _set_event_threadsafe(runner.loop, runner.pause_event)
    update_task_status(task_id, "running")
    return True


def cancel_task(task_id):
    runner = RUNNERS.get(task_id)
    row = fetch_task_row(task_id)
    if not row:
        return False
    if row["status"] in STATUS_TERMINAL:
        return False
    if runner:
        _set_event_threadsafe(runner.loop, runner.pause_event)
        _set_event_threadsafe(runner.loop, runner.cancel_event)
    update_task_status(task_id, "cancelled", finished_at=now_iso())
    RUNNERS.pop(task_id, None)
    return True


def set_task_concurrency(task_id, new_concurrency):
    runner = RUNNERS.get(task_id)
    row = fetch_task_row(task_id)
    if not row:
        return False
    if row["status"] not in STATUS_ACTIVE:
        return False
    try:
        n = int(new_concurrency)
    except (TypeError, ValueError):
        return False
    if n < MIN_CONCURRENCY:
        n = MIN_CONCURRENCY
    if n > MAX_CONCURRENCY:
        n = MAX_CONCURRENCY
    if runner:
        if runner.degraded:
            return False
        runner.concurrency = n
        runner.effective_concurrency = n
    import main
    conn = main.get_db()
    try:
        conn.execute(
            "UPDATE tasks SET concurrency=?, updated_at=? WHERE id=?",
            (n, now_iso(), task_id),
        )
        conn.commit()
    finally:
        conn.close()
    return True


def cancel_tasks_for_project(pid):
    """Called from delete_proj before FK CASCADE removes rows.
    Task 12: also cancels analysis_jobs."""
    count = 0
    for tid, runner in list(RUNNERS.items()):
        if runner.project_id != pid:
            continue
        _set_event_threadsafe(runner.loop, runner.pause_event)
        _set_event_threadsafe(runner.loop, runner.cancel_event)
        RUNNERS.pop(tid, None)
        count += 1
    import main
    conn = main.get_db()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status='cancelled', finished_at=?, updated_at=? "
            "WHERE project_id=? AND status IN ('queued','running','paused','interrupted')",
            (now_iso(), now_iso(), pid),
        )
        # Task 12: also cancel analysis_jobs
        try:
            conn.execute(
                "UPDATE analysis_jobs SET status='cancelled', finished_at=?, updated_at=? "
                "WHERE project_id=? AND status IN ('queued','running','pausing','paused')",
                (now_iso(), now_iso(), pid),
            )
        except Exception:
            pass  # analysis_jobs table may not exist
        conn.commit()
        count += cur.rowcount
    finally:
        conn.close()
    return count
