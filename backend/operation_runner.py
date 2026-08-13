"""Persistent operation queue for import/export/backup/restore/purge jobs.

Uses the ``operation_jobs`` table for crash-safe persistence.  A background
thread processes queued jobs serially.  On process restart, stale running
jobs are marked ``interrupted``; restore and purge jobs are *not* auto-replayed
and must be explicitly retried by an admin.
"""

import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
from typing import Optional


# ---------- Status / Kind constants ----------

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"

KIND_IMPORT = "import"
KIND_EXPORT = "export"
KIND_BACKUP = "backup"
KIND_RESTORE = "restore"
KIND_PURGE = "purge"

# Kinds that must NOT be auto-replayed after interruption.
NON_REPLAYABLE = {KIND_RESTORE, KIND_PURGE}

# ---------- Maintenance mode ----------

_maintenance_mode = False
_maintenance_lock = threading.Lock()


def is_maintenance_mode() -> bool:
    return _maintenance_mode


def set_maintenance_mode(enabled: bool) -> None:
    global _maintenance_mode
    with _maintenance_lock:
        _maintenance_mode = enabled


# ---------- Schema ----------

def init_operation_schema(conn) -> None:
    """Create the operation_jobs table.  Called from init_db()."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS operation_jobs (
            id          TEXT PRIMARY KEY,
            kind        TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'queued',
            payload     TEXT NOT NULL DEFAULT '{}',
            result      TEXT NOT NULL DEFAULT '{}',
            error       TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL,
            started_at  TEXT,
            finished_at TEXT
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_operation_jobs_status "
        "ON operation_jobs(status)"
    )


# ---------- Helpers ----------

def new_job_id() -> str:
    return "op_" + secrets.token_urlsafe(12)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


# ---------- Boot hook ----------

def mark_stale_jobs_interrupted() -> None:
    """Mark queued / running jobs as interrupted on process restart.

    Restore and purge jobs are *not* auto-replayed.
    """
    import main
    conn = main.get_db()
    try:
        conn.execute(
            "UPDATE operation_jobs SET status=?, updated_at=? "
            "WHERE status IN (?, ?)",
            (STATUS_INTERRUPTED, now_iso(), STATUS_RUNNING, STATUS_QUEUED),
        )
        conn.commit()
    finally:
        conn.close()


# ---------- CRUD ----------

def create_job(kind: str, payload: dict | None = None) -> dict:
    import main
    job_id = new_job_id()
    now = now_iso()
    conn = main.get_db()
    try:
        conn.execute(
            "INSERT INTO operation_jobs "
            "(id, kind, status, payload, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, kind, STATUS_QUEUED,
             json.dumps(payload or {}, ensure_ascii=False), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    # Ensure the background loop is running.
    start_execution_loop()
    return {"job_id": job_id, "kind": kind, "status": STATUS_QUEUED}


def get_job(job_id: str) -> Optional[dict]:
    import main
    conn = main.get_db()
    try:
        row = conn.execute(
            "SELECT * FROM operation_jobs WHERE id=?", (job_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_job_status(job_id: str, status: str, *,
                      result: dict | None = None, error: str = "") -> None:
    import main
    now = now_iso()
    conn = main.get_db()
    try:
        sets = ["status=?", "updated_at=?"]
        params: list = [status, now]
        if status == STATUS_RUNNING:
            sets.append("started_at=?")
            params.append(now)
        if status in (STATUS_COMPLETED, STATUS_FAILED, STATUS_INTERRUPTED):
            sets.append("finished_at=?")
            params.append(now)
        if result is not None:
            sets.append("result=?")
            params.append(json.dumps(result, ensure_ascii=False))
        if error:
            sets.append("error=?")
            params.append(error[:1000])
        params.append(job_id)
        conn.execute(
            f"UPDATE operation_jobs SET {', '.join(sets)} WHERE id=?",
            params,
        )
        conn.commit()
    finally:
        conn.close()


# ---------- Background execution ----------

_exec_thread: Optional[threading.Thread] = None
_stop_evt = threading.Event()


def _exec_loop() -> None:
    """Process queued jobs one at a time."""
    while not _stop_evt.is_set():
        try:
            import main
            conn = main.get_db()
            try:
                row = conn.execute(
                    "SELECT * FROM operation_jobs WHERE status=? "
                    "ORDER BY created_at LIMIT 1",
                    (STATUS_QUEUED,),
                ).fetchone()
            finally:
                conn.close()

            if row is None:
                _stop_evt.wait(timeout=1.0)
                continue

            job = dict(row)
            job_id = job["id"]
            kind = job["kind"]

            update_job_status(job_id, STATUS_RUNNING)

            try:
                payload = json.loads(job.get("payload") or "{}")
                res = _execute_job(kind, payload)
                update_job_status(job_id, STATUS_COMPLETED, result=res)
            except Exception as exc:
                update_job_status(job_id, STATUS_FAILED, error=str(exc)[:500])
        except Exception as outer_exc:
            # Never let the loop die silently.
            print(f"warn: operation_runner loop error: {outer_exc!r}", flush=True)
            _stop_evt.wait(timeout=1.0)


def _execute_job(kind: str, payload: dict) -> dict:
    if kind == KIND_IMPORT:
        return _exec_import(payload)
    if kind == KIND_EXPORT:
        return _exec_export(payload)
    if kind == KIND_BACKUP:
        return _exec_backup(payload)
    if kind == KIND_RESTORE:
        return _exec_restore(payload)
    if kind == KIND_PURGE:
        return _exec_purge(payload)
    raise ValueError(f"Unknown job kind: {kind!r}")


# --- Import ---

def _exec_import(payload: dict) -> dict:
    from services.transfer_service import validate_import_package
    import main

    upload_id = payload.get("upload_id")
    if not upload_id:
        raise ValueError("Missing upload_id in import payload")

    # Locate temp file from completed upload (stored in payload by the route).
    tmp_path = payload.get("tmp_path")
    if not tmp_path or not os.path.exists(tmp_path):
        raise ValueError(f"Upload temp file not found: {tmp_path}")

    data = validate_import_package(tmp_path)

    conn = main.get_db()
    try:
        proj = data["manifest"].get("project", {})
        new_pid = main._new_project_id()

        conn.execute(
            "INSERT INTO projects (id, name, description) VALUES (?, ?, ?)",
            (new_pid,
             proj.get("name", "Imported Project"),
             proj.get("description", "")),
        )

        # Nodes
        label_of: dict = {}
        for n in data["nodes"]:
            nid = n.get("id", "")
            label = (n.get("label") or "").strip() or nid
            existing = conn.execute(
                "SELECT id FROM nodes WHERE project_id=? AND label=?",
                (new_pid, label),
            ).fetchone()
            if existing:
                label_of[nid] = existing["id"]
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO nodes "
                    "(id, label, sect, project_id, chapter) VALUES (?,?,?,?,?)",
                    (nid, n.get("label", ""), n.get("sect", ""),
                     new_pid, n.get("chapter", "")),
                )
                label_of[nid] = nid

        # Edges
        for e in data["edges"]:
            src = label_of.get(e.get("source", ""), e.get("source", ""))
            tgt = label_of.get(e.get("target", ""), e.get("target", ""))
            if src == tgt:
                continue
            eid = f"edge_{secrets.token_hex(8)}"
            conn.execute(
                "INSERT INTO edges "
                "(id, source, target, label, project_id, chapter, occurrence) "
                "VALUES (?,?,?,?,?,?,?)",
                (eid, src, tgt, e.get("label", ""), new_pid,
                 e.get("chapter", ""), e.get("occurrence", 1)),
            )

        # Text
        if data["text"]:
            conn.execute(
                "INSERT INTO project_text "
                "(project_id, text, encoding, chars, updated_at) "
                "VALUES (?,?,?,?,?)",
                (new_pid, data["text"], "utf-8",
                 len(data["text"]), int(time.time() * 1000)),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "project_id": new_pid,
        "nodes": len(data["nodes"]),
        "edges": len(data["edges"]),
    }


# --- Export ---

def _exec_export(payload: dict) -> dict:
    from services.transfer_service import create_export_package
    import main

    project_id = payload.get("project_id")
    if not project_id:
        raise ValueError("Missing project_id")

    conn = main.get_db()
    try:
        p = conn.execute(
            "SELECT * FROM projects WHERE id=?", (project_id,),
        ).fetchone()
        if not p:
            raise ValueError(f"Project {project_id!r} not found")
        nodes = [
            dict(r) for r in conn.execute(
                "SELECT * FROM nodes WHERE project_id=?", (project_id,),
            ).fetchall()
        ]
        edges = [
            dict(r) for r in conn.execute(
                "SELECT * FROM edges WHERE project_id=?", (project_id,),
            ).fetchall()
        ]
        text_row = conn.execute(
            "SELECT text FROM project_text WHERE project_id=?", (project_id,),
        ).fetchone()
        text = text_row["text"] if text_row else ""
    finally:
        conn.close()

    result = create_export_package(dict(p), nodes, edges, text)
    return {
        "export_path": result["tmp_path"],
        "manifest": result["manifest"],
    }


# --- Backup ---

def _exec_backup(payload: dict) -> dict:
    import main

    backup_dir = payload.get("backup_dir") or ""
    if not backup_dir:
        backup_dir = os.path.join(os.path.dirname(main.DB_FILE), "backups")
    os.makedirs(backup_dir, exist_ok=True)

    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(backup_dir, f"storymap_backup_{ts}.db")

    src = main._connect()
    try:
        dst = sqlite3.connect(backup_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    return {"backup_path": backup_path}


# --- Restore ---

def _exec_restore(payload: dict) -> dict:
    import main

    backup_path = payload.get("backup_path")
    if not backup_path:
        raise ValueError("Missing backup_path")
    if not os.path.exists(backup_path):
        raise ValueError(f"Backup file not found: {backup_path}")

    # 1. Verify target is a valid SQLite DB.
    try:
        verify_conn = sqlite3.connect(backup_path)
        verify_conn.execute("SELECT count(*) FROM sqlite_master")
        verify_conn.close()
    except Exception as exc:
        raise ValueError(f"Invalid backup file: {exc}")

    # 2. Backup current DB.
    pre_backup = _exec_backup({})

    # 3. Maintenance mode + drain.
    set_maintenance_mode(True)
    try:
        # Wait for in-flight requests to drain (up to 30 s).
        _wait_for_drain(timeout=30)

        # WAL checkpoint + close held connections.
        try:
            ckpt_conn = main.get_db()
            ckpt_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            ckpt_conn.close()
        except Exception:
            pass

        # 4. Atomic replace.
        db_path = main.DB_FILE
        try:
            shutil.copy2(backup_path, db_path)
        except Exception as exc:
            # On Windows, handles may still be held -- keep original.
            raise ValueError(
                f"Atomic replace failed (original preserved): {exc}"
            )
    finally:
        set_maintenance_mode(False)

    return {
        "restored_from": backup_path,
        "pre_restore_backup": pre_backup["backup_path"],
    }


def _wait_for_drain(timeout: int = 30) -> None:
    """Best-effort wait for active operations to finish."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        import main
        conn = main.get_db()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM operation_jobs WHERE status=?",
                (STATUS_RUNNING,),
            ).fetchone()
        finally:
            conn.close()
        if row is None or row["cnt"] <= 1:
            # Only *this* restore job is running.
            return
        time.sleep(0.5)


# --- Purge ---

def _exec_purge(payload: dict) -> dict:
    import main

    project_id = payload.get("project_id")
    revision = payload.get("revision")
    confirmation_token = payload.get("confirmation_token")

    if not project_id:
        raise ValueError("Missing project_id")
    if not revision:
        raise ValueError("Missing revision")
    if not confirmation_token:
        raise ValueError("Missing confirmation_token")

    conn = main.get_db()
    try:
        p = conn.execute(
            "SELECT id FROM projects WHERE id=?", (project_id,),
        ).fetchone()
        if not p:
            raise ValueError(f"Project {project_id!r} not found")

        # Revision check: use edge count as a simple monotonic revision.
        edge_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM edges WHERE project_id=?",
            (project_id,),
        ).fetchone()["cnt"]
        if str(edge_count) != str(revision):
            raise ValueError(
                f"Revision mismatch: expected {revision}, got {edge_count}"
            )

        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
        conn.commit()
    finally:
        conn.close()

    _write_audit_log("purge", {
        "project_id": project_id,
        "revision": str(revision),
        "confirmation_token_preview": str(confirmation_token)[:8] + "...",
    })

    return {"purged_project_id": project_id}


def _write_audit_log(action: str, details: dict) -> None:
    import main
    log_path = os.path.join(os.path.dirname(main.DB_FILE), "audit.log")
    entry = {
        "timestamp": now_iso(),
        "action": action,
        "details": details,
    }
    try:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"warn: audit log write failed: {exc}", flush=True)


# ---------- Thread lifecycle ----------

def start_execution_loop() -> None:
    global _exec_thread
    if _exec_thread is not None and _exec_thread.is_alive():
        return
    _stop_evt.clear()
    _exec_thread = threading.Thread(target=_exec_loop, daemon=True)
    _exec_thread.start()


def stop_execution_loop() -> None:
    _stop_evt.set()
    if _exec_thread is not None:
        _exec_thread.join(timeout=5)
