"""Pydantic models for analysis jobs (Task 9 prerequisite)."""

from pydantic import BaseModel, Field, ConfigDict
from typing import Optional, List


class JobCreate(BaseModel):
    """Request body for POST /api/v1/projects/{pid}/analysis-jobs."""
    model_config = ConfigDict(extra="ignore")

    source_version_ids: List[str] = Field(default_factory=list)
    profile: str = Field("default", max_length=64)
    model_id: Optional[str] = Field(None, max_length=128)
    prompt_version: str = Field("", max_length=64)
    options: dict = Field(default_factory=dict)
    external_ref: Optional[str] = Field(None, max_length=256)


class JobStatus(BaseModel):
    """Response model for job state."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    project_id: str
    status: str
    stage: str = ""
    profile: str = "default"
    model_id: str = ""
    prompt_version: str = ""
    input_hash: str = ""
    total_chunks: int = 0
    completed_chunks: int = 0
    error_code: str = ""
    error_message: str = ""
    warnings: List[str] = Field(default_factory=list)
    result_set_id: Optional[str] = None
    created_at: str = ""
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class ChunkStatus(BaseModel):
    """Per-chunk status within a job."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    chunk_index: int
    status: str
    attempts: int = 0
    error_code: str = ""
    error_message: str = ""
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
