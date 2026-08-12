"""Job repository — CRUD for analysis_jobs, analysis_job_chunks, and drafts."""

import json
import secrets
import sqlite3
import time


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _new_id() -> str:
    return "job_" + secrets.token_urlsafe(12)


class JobRepository:
    """Low-level DB operations for analysis jobs."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---- Job CRUD ----

    def create_job(self, project_id: str, *, total_chunks: int = 0,
                   profile: str = "default", model_id: str = "",
                   prompt_version: str = "", input_hash: str = "",
                   options_json: str = "{}", external_ref: str | None = None) -> str:
        job_id = _new_id()
        now = _now_iso()
        self.conn.execute(
            "INSERT INTO analysis_jobs "
            "(id, project_id, status, profile, model_id, prompt_version, "
            "input_hash, options_json, external_ref, total_chunks, "
            "created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, project_id, "queued", profile, model_id, prompt_version,
             input_hash, options_json, external_ref, total_chunks, now, now),
        )
        return job_id

    def get_job(self, job_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM analysis_jobs WHERE id=?", (job_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_status(self, job_id: str, status: str, **kwargs):
        sets = ["status=?", "updated_at=?"]
        params = [status, _now_iso()]
        for col in ("started_at", "finished_at", "error_code", "error_message",
                     "result_set_id", "worker_id", "lease_expires_at",
                     "completed_chunks", "total_chunks"):
            if col in kwargs:
                sets.append(f"{col}=?")
                params.append(kwargs[col])
        params.append(job_id)
        self.conn.execute(
            f"UPDATE analysis_jobs SET {', '.join(sets)} WHERE id=?", params
        )

    def claim_job(self, job_id: str, worker_id: str, lease_seconds: int = 45) -> bool:
        """Atomic claim: set worker_id + lease + running if still queued."""
        now = _now_iso()
        lease = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
        )
        cur = self.conn.execute(
            "UPDATE analysis_jobs SET status='running', worker_id=?, "
            "lease_expires_at=?, started_at=COALESCE(started_at, ?), updated_at=? "
            "WHERE id=? AND status='queued'",
            (worker_id, lease, now, now, job_id),
        )
        return cur.rowcount > 0

    def renew_lease(self, job_id: str, worker_id: str, lease_seconds: int = 45) -> bool:
        lease = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + lease_seconds)
        )
        cur = self.conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at=?, updated_at=? "
            "WHERE id=? AND worker_id=? AND status='running'",
            (lease, _now_iso(), job_id, worker_id),
        )
        return cur.rowcount > 0

    def expire_stale_jobs(self, grace_seconds: int = 60) -> list[str]:
        """Return jobs whose lease expired; set them back to queued."""
        cutoff = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - grace_seconds)
        )
        rows = self.conn.execute(
            "SELECT id FROM analysis_jobs "
            "WHERE status='running' AND lease_expires_at<?",
            (cutoff,),
        ).fetchall()
        ids = [r["id"] for r in rows]
        for jid in ids:
            self.conn.execute(
                "UPDATE analysis_jobs SET status='queued', worker_id=NULL, "
                "lease_expires_at=NULL, updated_at=? WHERE id=?",
                (_now_iso(), jid),
            )
        return ids

    # ---- Chunk tracking ----

    def insert_chunks(self, job_id: str, total: int):
        for i in range(total):
            self.conn.execute(
                "INSERT OR IGNORE INTO analysis_job_chunks "
                "(job_id, chunk_index, status) VALUES (?,?,'pending')",
                (job_id, i),
            )

    def mark_chunk(self, job_id: str, chunk_index: int, status: str,
                   error_code: str = "", error_message: str = ""):
        now = _now_iso()
        self.conn.execute(
            "UPDATE analysis_job_chunks SET status=?, attempts=attempts+1, "
            "error_code=?, error_message=?, finished_at=? "
            "WHERE job_id=? AND chunk_index=?",
            (status, error_code, error_message, now, job_id, chunk_index),
        )

    def count_chunk_status(self, job_id: str) -> dict:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) as cnt FROM analysis_job_chunks "
            "WHERE job_id=? GROUP BY status", (job_id,)
        ).fetchall()
        return {r["status"]: r["cnt"] for r in rows}

    def get_pending_chunks(self, job_id: str) -> list[int]:
        rows = self.conn.execute(
            "SELECT chunk_index FROM analysis_job_chunks "
            "WHERE job_id=? AND status IN ('pending','failed') "
            "ORDER BY chunk_index", (job_id,)
        ).fetchall()
        return [r["chunk_index"] for r in rows]

    # ---- Draft storage ----

    def upsert_draft_entity(self, job_id: str, entity_key: str, payload: dict):
        self.conn.execute(
            "INSERT INTO analysis_draft_entities (job_id, entity_key, payload_json) "
            "VALUES (?,?,?) "
            "ON CONFLICT(job_id, entity_key) DO UPDATE SET payload_json=excluded.payload_json",
            (job_id, entity_key, json.dumps(payload, ensure_ascii=False)),
        )

    def upsert_draft_relationship(self, job_id: str, relationship_key: str, payload: dict):
        self.conn.execute(
            "INSERT INTO analysis_draft_relationships (job_id, relationship_key, payload_json) "
            "VALUES (?,?,?) "
            "ON CONFLICT(job_id, relationship_key) DO UPDATE SET payload_json=excluded.payload_json",
            (job_id, relationship_key, json.dumps(payload, ensure_ascii=False)),
        )

    def get_draft_entities(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT entity_key, payload_json FROM analysis_draft_entities WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [{"entity_key": r["entity_key"], **json.loads(r["payload_json"])} for r in rows]

    def get_draft_relationships(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT relationship_key, payload_json FROM analysis_draft_relationships WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [{"relationship_key": r["relationship_key"], **json.loads(r["payload_json"])} for r in rows]

    # ---- Source version tracking ----

    def add_source_version(self, job_id: str, source_version_id: str, role: str = "primary"):
        self.conn.execute(
            "INSERT OR IGNORE INTO analysis_job_sources "
            "(job_id, source_version_id, role) VALUES (?,?,?)",
            (job_id, source_version_id, role),
        )

    def get_source_versions(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT source_version_id, role FROM analysis_job_sources WHERE job_id=?",
            (job_id,),
        ).fetchall()
        return [dict(r) for r in rows]
