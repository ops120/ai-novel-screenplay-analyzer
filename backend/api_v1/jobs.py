"""API routes for the durable AnalysisJob system.

Routes:
  POST   /analysis-jobs              – submit a new job
  GET    /analysis-jobs              – list jobs (optional ?profile=&status= filters)
  GET    /analysis-jobs/{id}         – single job detail
  GET    /analysis-jobs/{id}/result  – job detail + chunk list
  POST   /analysis-jobs/{id}/pause   – request pause
  POST   /analysis-jobs/{id}/resume  – resume a paused job
  POST   /analysis-jobs/{id}/cancel  – cancel a job
  POST   /analysis-jobs/{id}/retry   – retry failed chunks
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from schemas_v1.jobs import (
    JobCancelRequest,
    JobCreateRequest,
    JobPauseRequest,
    JobResponse,
    JobResumeRequest,
    JobResultResponse,
    JobRetryRequest,
)
from services import job_service

router = APIRouter()


def _get_conn():
    """Import main.get_db lazily to avoid circular imports at module level."""
    import main
    return main.get_db()


@router.post("/analysis-jobs", response_model=JobResponse, status_code=201)
def submit_job(body: JobCreateRequest, project_id: Optional[str] = Query(None)):
    conn = _get_conn()
    try:
        return job_service.submit_job(conn, body, project_id=project_id)
    finally:
        conn.close()


@router.get("/analysis-jobs", response_model=list[JobResponse])
def list_jobs(
    profile: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
):
    conn = _get_conn()
    try:
        return job_service.list_jobs(conn, profile=profile, status=status)
    finally:
        conn.close()


@router.get("/analysis-jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: str):
    conn = _get_conn()
    try:
        return job_service.get_job(conn, job_id)
    finally:
        conn.close()


@router.get("/analysis-jobs/{job_id}/result", response_model=JobResultResponse)
def get_job_result(job_id: str):
    conn = _get_conn()
    try:
        return job_service.get_job_result(conn, job_id)
    finally:
        conn.close()


@router.post("/analysis-jobs/{job_id}/pause", response_model=JobResponse)
def pause_job(job_id: str, body: JobPauseRequest = None):
    conn = _get_conn()
    try:
        return job_service.pause_job(conn, job_id)
    finally:
        conn.close()


@router.post("/analysis-jobs/{job_id}/resume", response_model=JobResponse)
def resume_job(job_id: str, body: JobResumeRequest = None):
    conn = _get_conn()
    try:
        return job_service.resume_job(conn, job_id)
    finally:
        conn.close()


@router.post("/analysis-jobs/{job_id}/cancel", response_model=JobResponse)
def cancel_job(job_id: str, body: JobCancelRequest = None):
    conn = _get_conn()
    try:
        return job_service.cancel_job(conn, job_id)
    finally:
        conn.close()


@router.post("/analysis-jobs/{job_id}/retry", response_model=JobResponse)
def retry_job(job_id: str):
    conn = _get_conn()
    try:
        return job_service.retry_job(conn, job_id)
    finally:
        conn.close()
