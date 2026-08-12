"""Pydantic models for platform events.

Events contain only cursor, type, IDs, timestamp, and index payload.
NO body, evidence, or secrets.
"""

from typing import Optional
from pydantic import BaseModel, Field


class EventOut(BaseModel):
    """Single event returned by the events API."""
    cursor: int
    event_type: str
    project_id: str
    resource_type: str
    resource_id: str
    payload_json: str = "{}"
    occurred_at: str


class EventListResponse(BaseModel):
    """Paginated event list response."""
    items: list[EventOut] = Field(default_factory=list)
    next_cursor: Optional[int] = None
    has_more: bool = False
