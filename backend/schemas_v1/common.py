"""Common response schemas for the v1 API.

Paged list envelope: {items, next_cursor, has_more}
Error envelope: {error: {code, message, details, request_id}}
"""

from __future__ import annotations

from typing import Any, Generic, List, Optional, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class ErrorDetail(BaseModel):
    """Individual error detail."""
    code: str
    message: str
    details: Optional[Any] = None
    request_id: Optional[str] = None


class ErrorResponse(BaseModel):
    """Unified error response: {"error": {code, message, details, request_id}}."""
    error: ErrorDetail


class PagedResponse(BaseModel, Generic[T]):
    """Paginated list envelope."""
    items: List[T] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False
