"""API security middleware and rate-limit dependency (PS-02).

``SecurityMiddleware`` is a pure ASGI middleware (no ``BaseHTTPMiddleware`` so
streaming responses are untouched) implementing:

- explicit CORS allowlist with correct preflight handling;
- baseline security headers (+ optional HSTS, ``Cache-Control: no-store``);
- request body limit enforced both from ``Content-Length`` and while streaming.

Rate limiting lives next to it as a FastAPI dependency so the principal comes
from the authenticated ``AuthContext`` (never from client-supplied headers).
It uses a shared Redis token bucket and never reads or logs request bodies or
authorization headers.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.auth import AuthContextDep
from app.config import SecurityConfig, settings
from app.db.redis_client import get_redis_client
from app.observability.logging import request_id_ctx
from app.observability.metrics import rate_limit_rejections_total
from app.services.rate_limiter import RateLimiterUnavailable, RedisTokenBucketLimiter

logger = logging.getLogger(__name__)


def get_security_config() -> SecurityConfig:
    """Dependency for security settings (overridable in tests)."""
    return settings.security


SecurityConfigDep = Annotated[SecurityConfig, Depends(get_security_config)]


class _BodyTooLarge(StarletteHTTPException):
    """Raised when streamed body bytes exceed the limit (survives FastAPI body parsing)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=413,
            detail="Request body too large",
        )


class SecurityMiddleware:
    """CORS, security headers and streaming request size limit (PS-02)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        config: SecurityConfig,
        metrics_path: str = "/metrics",
    ) -> None:
        self._app = app
        self._config = config
        self._metrics_path = metrics_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        origin = _header(scope, b"origin")
        cors_headers = self._cors_headers(origin, scope=scope, preflight=False)

        # Preflight must succeed before body-limit and rate-limit checks.
        if (
            scope["method"] == "OPTIONS"
            and origin
            and _header(scope, b"access-control-request-method")
        ):
            preflight_headers = self._cors_headers(origin, scope=scope, preflight=True)
            await send(
                {
                    "type": "http.response.start",
                    "status": status.HTTP_204_NO_CONTENT,
                    "headers": security_headers(self._config, self._metrics_path, scope)
                    + preflight_headers,
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        max_bytes = self._config.max_request_body_bytes
        content_length = _header(scope, b"content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = -1
            if declared > max_bytes or declared < 0:
                await self._send_error(send, cors_headers, 413, "Request body too large")
                return

        consumed = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > max_bytes:
                    raise _BodyTooLarge
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                extra = security_headers(self._config, self._metrics_path, scope) + cors_headers
                message = {
                    **message,
                    "headers": _merge_headers(message.get("headers", []), extra),
                }
            await send(message)

        try:
            await self._app(scope, limited_receive, send_with_headers)
        except _BodyTooLarge:
            if not response_started:
                await self._send_error(
                    send,
                    cors_headers,
                    413,
                    "Request body too large",
                )

    def _cors_headers(
        self, origin: str | None, *, scope: Scope, preflight: bool
    ) -> list[tuple[bytes, bytes]]:
        if not origin:
            return []
        allowed = self._config.cors_origins
        allow_all = "*" in allowed
        if not allow_all and origin not in allowed:
            return []

        cfg = self._config
        headers: list[tuple[bytes, bytes]] = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"vary", b"Origin"),
        ]
        if cfg.cors_allow_credentials and not allow_all:
            headers.append((b"access-control-allow-credentials", b"true"))
        if preflight:
            requested = _header(scope, b"access-control-request-headers")
            allow_headers = requested if requested else ", ".join(cfg.cors_allow_headers)
            headers.extend(
                [
                    (b"access-control-allow-methods", ", ".join(cfg.cors_allow_methods).encode()),
                    (b"access-control-allow-headers", allow_headers.encode("latin-1")),
                    (b"access-control-max-age", str(cfg.cors_max_age).encode()),
                ]
            )
            headers.append((b"vary", b"Access-Control-Request-Headers"))
        return headers

    async def _send_error(
        self,
        send: Send,
        cors_headers: list[tuple[bytes, bytes]],
        status_code: int,
        detail: str,
    ) -> None:
        body = json.dumps({"detail": detail, "request_id": request_id_ctx.get() or ""}).encode(
            "utf-8"
        )
        headers = security_headers(self._config, self._metrics_path, {}) + cors_headers
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body)).encode("ascii")))
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return bytes(value).decode("latin-1")
    return None


def _merge_headers(
    existing: list[tuple[bytes, bytes]], extra: list[tuple[bytes, bytes]]
) -> list[tuple[bytes, bytes]]:
    """Append security/CORS headers without duplicating existing keys."""
    present = {key.lower() for key, _ in existing}
    merged = list(existing)
    for key, value in extra:
        if key.lower() == b"vary":
            # Multiple Vary headers are legal but combine into one for clarity.
            for idx, (existing_key, existing_value) in enumerate(merged):
                if existing_key.lower() == b"vary":
                    values = {part.strip().lower() for part in existing_value.split(b",")}
                    for part in value.split(b","):
                        values.add(part.strip().lower())
                    merged[idx] = (existing_key, b", ".join(sorted(values)))
                    break
            else:
                merged.append((key, value))
        elif key.lower() not in present:
            merged.append((key, value))
            present.add(key.lower())
    return merged


def security_headers(
    config: SecurityConfig, metrics_path: str, scope: Scope
) -> list[tuple[bytes, bytes]]:
    headers: list[tuple[bytes, bytes]] = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    ]
    if config.tls_enabled:
        headers.append(
            (b"strict-transport-security", f"max-age={config.hsts_max_age_seconds}".encode())
        )
    path = scope.get("path", "")
    if not path.startswith("/health") and path != metrics_path:
        headers.append((b"cache-control", b"no-store"))
    return headers


# ---------------------------------------------------------------------------
# Redis token-bucket rate limiting (PS-02)
# ---------------------------------------------------------------------------


def get_rate_limiter(
    redis_client: Annotated[Any, Depends(get_redis_client)],
    config: SecurityConfigDep,
) -> RedisTokenBucketLimiter:
    """Dependency for the shared Redis token-bucket limiter."""
    return RedisTokenBucketLimiter(redis_client=redis_client, config=config)


RateLimiterDep = Annotated[RedisTokenBucketLimiter, Depends(get_rate_limiter)]


async def enforce_rate_limit(
    request: Request,
    limiter: RateLimiterDep,
    config: SecurityConfigDep,
    auth: AuthContextDep,
) -> None:
    """Apply per-tenant/key/route token bucket to API write/search routes.

    Depends on ``AuthContextDep`` so FastAPI resolves authentication once per
    request and the bucket is keyed by the trusted principal, not headers.
    """
    if not config.rate_limit_enabled:
        return

    path = request.url.path
    if path == "/search":
        route = "search"
    elif path == "/search/click":
        route = "search_click"
    elif path == "/index" or path.startswith("/index/"):
        route = "index"
    else:
        return

    principal = (
        str(auth.tenant_id) if auth.role == "tenant" and auth.tenant_id else str(auth.key_id)
    )
    try:
        decision = await limiter.acquire(f"{route}:{auth.role}:{principal}")
    except RateLimiterUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable",
        ) from exc
    if not decision.allowed:
        rate_limit_rejections_total.labels(route=route).inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers=decision.headers,
        )
