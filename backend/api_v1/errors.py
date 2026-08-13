"""Unified error handling for v1 API.

All v1 error responses follow the shape:
    {"error": {"code": "...", "message": "...", "details": ..., "request_id": "..."}}
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from schemas_v1.common import ErrorResponse, ErrorDetail


def v1_error_response(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    details=None,
) -> JSONResponse:
    """Build a unified v1 error JSONResponse."""
    body = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            details=details,
            request_id=request_id,
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(),
        headers={"X-Request-Id": request_id},
    )
