"""Request-ID middleware (ARCHITECT §11.4, P-15, PS-18).

Generates a UUID4 ``request_id`` for every incoming HTTP request, stores it
in ``contextvars`` so every log entry within the request carries it, and
returns it as the ``X-Request-ID`` response header.

PS-18: an incoming ``X-Request-ID`` is accepted only when it matches the
strict ``[A-Za-z0-9._-]{1,64}`` charset/length allowlist. Anything else
(including CRLF, quotes, unicode or oversized values) is discarded and
replaced with a fresh UUID4 — the raw header is never logged, preventing
log injection into JSON log lines and trace attributes.
"""

from __future__ import annotations

import re
import uuid

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.observability.logging import request_id_ctx, trace_id_ctx

SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def sanitize_request_id(raw: str | None) -> str:
    """Return *raw* if safe, otherwise a freshly generated UUID4 (PS-18)."""
    if raw is not None and SAFE_REQUEST_ID.fullmatch(raw):
        return raw
    return str(uuid.uuid4())


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach a validated ``request_id`` to every HTTP request/response cycle."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Never log or propagate the unvalidated header value.
        request_id = sanitize_request_id(request.headers.get("x-request-id"))
        # Store on scope state so handlers invoked by ServerErrorMiddleware
        # (outside this middleware on unhandled exceptions) still see it.
        request.state.request_id = request_id
        rid_token = request_id_ctx.set(request_id)

        # Set trace_id contextvar for non-OTel contexts
        try:
            from opentelemetry import trace

            current_span = trace.get_current_span()
            if current_span and current_span.get_span_context().trace_id:
                # Use OTel trace_id if available (32-char hex)
                trace_id = f"{current_span.get_span_context().trace_id:032x}"
            else:
                # Fallback to request_id for backward compatibility
                trace_id = request_id
        except Exception:
            trace_id = request_id  # Fallback

        tid_token = trace_id_ctx.set(trace_id)
        try:
            response = await call_next(request)
        finally:
            trace_id_ctx.reset(tid_token)
            request_id_ctx.reset(rid_token)
        response.headers["X-Request-ID"] = request_id
        return response
