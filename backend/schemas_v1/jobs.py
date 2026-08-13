"""Pydantic models for the durable AnalysisJob CRUD API.

State machine (only valid transitions):
  queued -> running | cancelled
  running -> pausing | succeeded | partial | failed | cancelled
  pausing -> paused | cancelled
  paused -> queued | cancelled
  partial -> queued
  failed -> queued
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


# --------------- State machine ---------------

class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    pausing = "pausing"
    paused = "paused"
    succeeded = "succeeded"
    partial = "partial"
    failed = "failed"
    cancelled = "cancelled"


class ChunkStatus(str, Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


VALID_TRANSITIONS: Dict[str, set] = {
    "queued":    {"running", "cancelled"},
    "running":   {"pausing", "succeeded", "partial", "failed", "cancelled"},
    "pausing":   {"paused", "cancelled"},
    "paused":    {"queued", "cancelled"},
    "partial":   {"queued"},
    "failed":    {"queued"},
}


def validate_transition(current: str, target: str) -> bool:
    """Return True when the transition is allowed."""
    allowed = VALID_TRANSITIONS.get(current, set())
    return target in allowed


# --------------- Request / Response schemas ---------------

class JobCreateRequest(BaseModel):
    """POST /analysis-jobs body.  All mutable fields are frozen at submit time."""
    model_config = ConfigDict(extra="ignore")

    source_version_ids: List[str] = Field(default_factory=list)
    profile: str = Field("default", min_length=1, max_length=128)
    model_id: Optional[str] = Field(None, max_length=128)
    options: Dict[str, Any] = Field(default_factory=dict)
    external_ref: str = Field("", max_length=256)
    prompt_version: str = Field("v1", max_length=32)


class JobResponse(BaseModel):
    """Full job representation returned by the API."""
    model_config = ConfigDict(extra="ignore")

    id: str
    source_version_ids: List[str] = Field(default_factory=list)
    profile: str = ""
    model_id: str = ""
    input_hash: str = ""
    status: str = ""
    worker_id: Optional[str] = None
    lease_expires_at: Optional[str] = None
    options: Dict[str, Any] = Field(default_factory=dict)
    external_ref: str = ""
    prompt_version: str = "v1"
    total_chunks: int = 0
    succeeded_chunks: int = 0
    failed_chunks: int = 0
    result_set_id: Optional[str] = None
    error_summary: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class ChunkDetail(BaseModel):
    """Per-chunk detail included in the result payload."""
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    chunk_index: int = 0
    status: str = ""
    retry_count: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class JobResultResponse(JobResponse):
    """GET /analysis-jobs/{id}/result adds chunk list."""
    chunks: List[ChunkDetail] = Field(default_factory=list)


class JobPauseRequest(BaseModel):
    pass


class JobResumeRequest(BaseModel):
    pass


class JobCancelRequest(BaseModel):
    pass


class JobRetryRequest(BaseModel):
    pass
