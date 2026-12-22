"""Global API error handlers with uniform JSON shape (PS-02).

Every error response is ``{"detail": ..., "request_id": ...}``. Safe
``HTTPException`` details and status codes (404, 422, 504, ...) are preserved;
unexpected exceptions are logged with ``request_id`` and never echoed to the
client with their message, SQL, DSN, paths or traceback.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.middleware.security import _BodyTooLarge, security_headers
from app.observability.logging import request_id_ctx

logger = logging.getLogger(__name__)

_INTERNAL_ERROR = "Internal server error"
_VALIDATION_ERROR = "Request validation failed"


def _request_id(request: Request) -> str:
    """Resolve request_id from contextvar or scope state (500 bypasses middleware)."""
    return request_id_ctx.get() or getattr(request.state, "request_id", "")


def _error_response(
    request: Request,
    status_code: int,
    detail: Any,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    rid = _request_id(request)
    response_headers = dict(headers or {})
    if rid:
        response_headers.setdefault("X-Request-ID", rid)
    # ServerErrorMiddleware sends 500 responses directly, bypassing
    # SecurityMiddleware, so baseline security headers are added here as well.
    config = getattr(request.app.state, "security_config", None)
    if config is not None:
        metrics_path = getattr(request.app.state, "metrics_path", "/metrics")
        for key, value in security_headers(config, metrics_path, request.scope):
            response_headers.setdefault(key.decode("latin-1"), value.decode("latin-1"))
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "request_id": rid},
        headers=response_headers,
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Preserve intentional HTTP errors (including 404/422/504) and their headers."""
    assert isinstance(exc, StarletteHTTPException)
    return _error_response(request, exc.status_code, exc.detail, headers=exc.headers)


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return 422 without echoing raw input values, ctx or internal paths."""
    assert isinstance(exc, RequestValidationError)
    safe_errors = [
        {"loc": [str(part) for part in err.get("loc", [])], "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "detail": _VALIDATION_ERROR,
            "errors": safe_errors,
            "request_id": _request_id(request),
        },
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log the exception with request_id; respond with a generic 500."""
    rid = _request_id(request)
    # ServerErrorMiddleware handles 500 after RequestIDMiddleware resets the
    # contextvar — re-bind it so structlog's renderer emits the real request_id.
    token = request_id_ctx.set(rid)
    try:
        logger.exception("Unhandled exception [request_id=%s]", rid, extra={"request_id": rid})
    finally:
        request_id_ctx.reset(token)
    return _error_response(request, 500, _INTERNAL_ERROR)


async def body_too_large_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return 413 when the streaming body limit is exceeded (PS-02)."""
    assert isinstance(exc, _BodyTooLarge)
    return _error_response(request, 413, "Request body too large")


def register_error_handlers(app: FastAPI) -> None:
    """Install uniform error handlers on the FastAPI application."""
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(_BodyTooLarge, body_too_large_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
