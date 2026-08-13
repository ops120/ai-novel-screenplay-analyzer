"""Pydantic models for immutable source versions and chapter boundaries."""

from __future__ import annotations

from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional


# ---------- Source ----------


class SourceCreate(BaseModel):
    """POST /api/v1/sources body."""
    model_config = ConfigDict(extra="ignore")
    project_id: str = Field(..., min_length=1, max_length=128)
    name: str = Field("untitled", max_length=500)


class SourceOut(BaseModel):
    id: str
    project_id: str
    name: str
    created_at: str


# ---------- Source Version ----------


class VersionCreate(BaseModel):
    """POST /api/v1/sources/{source_id}/versions body."""
    model_config = ConfigDict(extra="ignore")
    text: str = Field(..., min_length=1, max_length=20_971_520)  # 20 MiB default
    external_revision_id: Optional[str] = Field(None, max_length=200)


class VersionOut(BaseModel):
    id: str
    source_id: str
    version_number: int
    content_hash: str
    char_count: int
    external_revision_id: Optional[str] = None
    deduplicated: bool = False
    created_at: str


# ---------- Content ----------


class ContentOut(BaseModel):
    source_id: str
    version_id: str
    version_number: int
    text: str
    content_hash: str
    char_count: int


# ---------- Chapter Boundary ----------


class ChapterBoundaryOut(BaseModel):
    chapter: str
    start_offset: int
    end_offset: int


class BoundarySetOut(BaseModel):
    id: str
    source_version_id: str
    detector_version: str
    manual: bool
    boundaries: List[ChapterBoundaryOut]
    created_at: str


# ---------- Chapter Detection Request ----------


class ChapterDetectRequest(BaseModel):
    """POST /api/v1/sources/{source_id}/versions/{version_id}/chapter-detection body."""
    model_config = ConfigDict(extra="ignore")
    detector_version: str = Field("v1", max_length=50)


class ChapterDetectResponse(BaseModel):
    boundary_set_id: str
    source_version_id: str
    detector_version: str
    boundaries: List[ChapterBoundaryOut]
    cached: bool = False


# ---------- Manual Boundary Revision ----------


class ManualBoundaryIn(BaseModel):
    chapter: str = Field(..., max_length=200)
    start_offset: int = Field(..., ge=0)
    end_offset: int = Field(..., ge=0)


class ManualBoundarySetCreate(BaseModel):
    """POST /api/v1/sources/{source_id}/versions/{version_id}/boundaries body."""
    model_config = ConfigDict(extra="ignore")
    boundaries: List[ManualBoundaryIn]
