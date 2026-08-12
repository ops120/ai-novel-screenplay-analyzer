"""Job service: submit, query, state transitions, checkpoint.

Business logic lives here; DB access goes through repositories.jobs.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from repositories import jobs as repo
from schemas_v1.jobs import (
    ChunkDetail,
    JobCreateRequest,
    JobResponse,
    JobResultResponse,
    JobStatus,
    validate_transition,
)


def _new_job_id() -> str:
    return "job_" + secrets.token_urlsafe(12)


def _compute_input_hash(
    source_version_ids: List[str],
    options: Dict[str, Any],
    model_id: str,
    prompt_version: str,
) -> str:
    """Deterministic hash from sorted source hashes + stable JSON options + model ID + prompt version."""
    sorted_ids = sorted(source_version_ids)
    stable_options = json.dumps(options, sort_keys=True, ensure_ascii=False)
    payload = f"{','.join(sorted_ids)}|{stable_options}|{model_id}|{prompt_version}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_default_model(conn) -> Optional[str]:
    """Return the default llm_models.id or None."""
    row = conn.execute(
        "SELECT id FROM llm_models WHERE is_default = 1 LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def _job_to_response(d: Dict[str, Any]) -> JobResponse:
    return JobResponse(
        id=d["id"],
        source_version_ids=d.get("source_version_ids", []),
        profile=d.get("profile", ""),
        model_id=d.get("model_id", ""),
        input_hash=d.get("input_hash", ""),
        status=d.get("status", ""),
        worker_id=d.get("worker_id"),
        lease_expires_at=d.get("lease_expires_at"),
        options=d.get("options", {}),
        external_ref=d.get("external_ref", ""),
        prompt_version=d.get("prompt_version", "v1"),
        total_chunks=d.get("total_chunks", 0),
        succeeded_chunks=d.get("succeeded_chunks", 0),
        failed_chunks=d.get("failed_chunks", 0),
        checkpoint=d.get("checkpoint"),
        error_summary=d.get("error_summary"),
        created_at=d.get("created_at"),
        updated_at=d.get("updated_at"),
        started_at=d.get("started_at"),
        finished_at=d.get("finished_at"),
        paused_at=d.get("paused_at"),
        resumed_at=d.get("resumed_at"),
    )


def _chunk_to_detail(d: Dict[str, Any]) -> ChunkDetail:
    return ChunkDetail(
        id=d["id"],
        chunk_index=d["chunk_index"],
        status=d["status"],
        retry_count=d.get("retry_count", 0),
        result=d.get("result"),
        error=d.get("error"),
    )


# --------------- Submit ---------------

def submit_job(
    conn,
    body: JobCreateRequest,
    *,
    project_id: Optional[str] = None,
) -> JobResponse:
    """Create a new AnalysisJob with frozen parameters.

    - Resolves default model_id if the client omits it.
    - Computes input_hash from frozen parameters.
    - Pre-Task-12 cross-engine mutex: rejects if old tasks are active.
    """
    # Pre-Task-12 cross-engine mutex
    if project_id:
        if repo.active_legacy_tasks_exist(conn, project_id):
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "error",
                    "error": "LEGACY_TASK_ACTIVE",
                    "message": f"项目 {project_id} 存在旧版活跃任务，请先取消后再提交",
                },
            )

    # Resolve model_id
    model_id = body.model_id
    if not model_id:
        model_id = _resolve_default_model(conn)
        if not model_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "error",
                    "error": "MODEL_NOT_CONFIGURED",
                    "message": "未指定 model_id 且无默认模型，请先配置默认模型或指定 model_id",
                },
            )
    else:
        # Validate the model exists
        row = conn.execute(
            "SELECT id FROM llm_models WHERE id = ?", (model_id,)
        ).fetchone()
        if not row:
            raise HTTPException(
                status_code=422,
                detail={
                    "status": "error",
                    "error": "model_not_registered",
                    "message": f"model_id={model_id!r} 未在 llm_models 中注册",
                },
            )

    input_hash = _compute_input_hash(
        body.source_version_ids, body.options, model_id, body.prompt_version
    )

    job_id = _new_job_id()
    total_chunks = len(body.source_version_ids)

    job = repo.create_job(
        conn,
        job_id=job_id,
        source_version_ids=body.source_version_ids,
        profile=body.profile,
        model_id=model_id,
        input_hash=input_hash,
        options=body.options,
        external_ref=body.external_ref,
        prompt_version=body.prompt_version,
        total_chunks=total_chunks,
    )
    repo.create_chunks(conn, job_id, total_chunks)
    conn.commit()

    # Re-read with counts
    return get_job(conn, job_id)


# --------------- Query ---------------

def get_job(conn, job_id: str) -> JobResponse:
    d = repo.get_job(conn, job_id)
    if not d:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    counts = repo.count_chunks_by_status(conn, job_id)
    d["succeeded_chunks"] = counts["succeeded"]
    d["failed_chunks"] = counts["failed"]
    return _job_to_response(d)


def list_jobs(
    conn, *, profile: Optional[str] = None, status: Optional[str] = None
) -> List[JobResponse]:
    rows = repo.list_jobs(conn, profile=profile, status=status)
    result = []
    for d in rows:
        counts = repo.count_chunks_by_status(conn, d["id"])
        d["succeeded_chunks"] = counts["succeeded"]
        d["failed_chunks"] = counts["failed"]
        result.append(_job_to_response(d))
    return result


def get_job_result(conn, job_id: str) -> JobResultResponse:
    d = repo.get_job(conn, job_id)
    if not d:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    counts = repo.count_chunks_by_status(conn, job_id)
    d["succeeded_chunks"] = counts["succeeded"]
    d["failed_chunks"] = counts["failed"]
    chunks_raw = repo.get_chunks(conn, job_id)
    chunks = [_chunk_to_detail(c) for c in chunks_raw]
    resp = _job_to_response(d)
    return JobResultResponse(**resp.model_dump(), chunks=chunks)


# --------------- State transitions ---------------

def _transition(conn, job_id: str, target: str, **extra) -> JobResponse:
    d = repo.get_job(conn, job_id)
    if not d:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    current = d["status"]
    if not validate_transition(current, target):
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "error": "INVALID_JOB_TRANSITION",
                "message": f"不能从 {current} 转换到 {target}",
            },
        )
    repo.update_job_status(conn, job_id, target, **extra)
    conn.commit()
    return get_job(conn, job_id)


def pause_job(conn, job_id: str) -> JobResponse:
    return _transition(conn, job_id, "pausing", paused_at=repo._now_iso())


def resume_job(conn, job_id: str) -> JobResponse:
    return _transition(conn, job_id, "queued", resumed_at=repo._now_iso())


def cancel_job(conn, job_id: str) -> JobResponse:
    now = repo._now_iso()
    return _transition(conn, job_id, "cancelled", finished_at=now)


def retry_job(conn, job_id: str) -> JobResponse:
    """Retry failed chunks: reset them to pending, set job back to queued."""
    d = repo.get_job(conn, job_id)
    if not d:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    current = d["status"]
    if not validate_transition(current, "queued"):
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "error": "INVALID_JOB_TRANSITION",
                "message": f"不能从 {current} 重试",
            },
        )

    # Reset failed chunks to pending
    failed_chunks = repo.get_failed_chunks(conn, job_id)
    for c in failed_chunks:
        repo.update_chunk_status(
            conn, c["id"], "pending", retry_count=c.get("retry_count", 0) + 1
        )

    repo.update_job_status(
        conn, job_id, "queued", error_summary=None, resumed_at=repo._now_iso()
    )
    conn.commit()
    return get_job(conn, job_id)


# --------------- Checkpoint helpers (called by runner) ---------------

def write_checkpoint(conn, job_id: str, checkpoint: Dict[str, Any]) -> None:
    repo.set_checkpoint(conn, job_id, checkpoint)
    conn.commit()
