"""Error envelope for ``/api/v1`` routes: ``{"error": {"code", "message"}}``.

Legacy routes keep FastAPI's ``{"detail": ...}`` shape until the dashboard
moves to v1 (Phase 4).
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Optional

from fastapi.responses import JSONResponse
from pydantic import BaseModel

V1_PREFIX = "/api/v1"


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """Body of every v1 error response."""

    error: ErrorDetail


def is_v1_path(path: str) -> bool:
    return path == V1_PREFIX or path.startswith(V1_PREFIX + "/")


def error_code(status_code: int) -> str:
    """Stable machine code from the HTTP status, e.g. 404 -> ``not_found``."""
    return HTTPStatus(status_code).phrase.lower().replace(" ", "_")


def error_response(
    status_code: int, message: str, headers: Optional[dict[str, str]] = None
) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=error_code(status_code), message=message))
    return JSONResponse(status_code=status_code, content=body.model_dump(), headers=headers)
