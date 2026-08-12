"""v1 Pydantic models for project CRUD with soft-archive semantics."""

from __future__ import annotations

from pydantic import BaseModel, Field, ConfigDict
from typing import Optional, List


class ProjectCreate(BaseModel):
    """POST /api/v1/projects body.

    external_ref: optional idempotency key; when provided, duplicate creates
    return the existing project instead of 409.
    """
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field("", max_length=2000)
    external_ref: Optional[str] = Field(None, max_length=200)


class ProjectUpdate(BaseModel):
    """PATCH /api/v1/projects/{project_id} body.

    revision: required optimistic-lock token; must match current row value.
    On success revision is incremented by 1.
    """
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    revision: int = Field(..., ge=0)


class ProjectOut(BaseModel):
    """Single project representation returned by the API."""
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    description: str = ""
    external_ref: Optional[str] = None
    revision: int = 0
    archived_at: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""


class ProjectListResponse(BaseModel):
    """Paginated project list with cursor."""
    model_config = ConfigDict(extra="ignore")

    items: List[ProjectOut] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False
