"""Unit tests for API security middleware, CORS, body limit and rate limiting (PS-02).

Runs without Docker: Redis is replaced by a deterministic fake implementing
the Lua token-bucket call, and authentication is overridden.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, Response
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.auth import AuthContext, get_auth_context
from app.api.errors import register_error_handlers
from app.api.middleware.request_id import RequestIDMiddleware
from app.api.middleware.security import (
    SecurityMiddleware,
    enforce_rate_limit,
    get_rate_limiter,
    get_security_config,
)
from app.config import SecurityConfig
from app.services.rate_limiter import RedisTokenBucketLimiter

_TENANT = uuid4()
_AUTH = AuthContext(tenant_id=_TENANT, role="tenant", key_id=uuid4())


class _FakeEvalRedis:
    """In-process model of the Lua token bucket (no Redis connection)."""

    def __init__(self) -> None:
        self.state: dict[str, tuple[float, float]] = {}
        self.calls = 0

    async def eval(
        self, script: str, numkeys: int, key: str, burst: int, rps: float, now_ms: int, ttl_ms: int
    ) -> list[int]:
        assert numkeys == 1
        assert "redis.call" in script
        self.calls += 1
        tokens, ts = self.state.get(key, (float(burst), float(now_ms)))
        tokens = min(float(burst), tokens + max(0, now_ms - ts) / 1000.0 * rps)
        allowed = tokens >= 1
        retry_ms = 0
        if allowed:
            tokens -= 1
        else:
            retry_ms = int((1 - tokens) / rps * 1000) + 1
        self.state[key] = (tokens, float(now_ms))
        reset_ms = int(now_ms + (burst - tokens) / rps * 1000)
        return [int(allowed), int(tokens), reset_ms, retry_ms]


class _FailingRedis:
    async def eval(self, *_args: Any, **_kwargs: Any) -> None:
        raise RedisConnectionError("redis down")


def _make_app(
    config: SecurityConfig,
    *,
    redis: Any | None = None,
    auth: AuthContext = _AUTH,
) -> FastAPI:
    app = FastAPI()
    app.add_middleware(SecurityMiddleware, config=config, metrics_path="/metrics")
    app.add_middleware(RequestIDMiddleware)
    register_error_handlers(app)

    app.dependency_overrides[get_security_config] = lambda: config
    app.dependency_overrides[get_auth_context] = lambda: auth
    if redis is not None:
        app.dependency_overrides[get_rate_limiter] = lambda: RedisTokenBucketLimiter(redis, config)

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response("metrics", media_type="text/plain")

    @app.post("/search", dependencies=[Depends(enforce_rate_limit)])
    async def search(body: dict[str, Any]) -> dict[str, bool]:
        return {"ok": True}

    @app.post("/search/click", dependencies=[Depends(enforce_rate_limit)])
    async def click(body: dict[str, Any]) -> dict[str, bool]:
        return {"logged": True}

    @app.post("/index", dependencies=[Depends(enforce_rate_limit)])
    async def index(body: dict[str, Any]) -> dict[str, bool]:
        return {"ok": True}

    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


class TestSecurityConfig:
    def test_safe_defaults(self) -> None:
        cfg = SecurityConfig()
        assert cfg.cors_origins == []
        assert cfg.cors_allow_credentials is False
        assert cfg.max_request_body_bytes == 1_048_576
        assert cfg.rate_limit_fail_open is True
        assert cfg.tls_enabled is False
        assert cfg.metrics_token is None

    def test_credentials_require_explicit_origins(self) -> None:
        with pytest.raises(ValidationError):
            SecurityConfig(cors_allow_credentials=True)
        with pytest.raises(ValidationError):
            SecurityConfig(cors_origins=["*"], cors_allow_credentials=True)
        assert SecurityConfig(
            cors_origins=["https://app.example"], cors_allow_credentials=True
        ).cors_allow_credentials

    def test_prod_rejects_unsafe_settings(self) -> None:
        cfg = SecurityConfig(cors_origins=["*"], metrics_token="secret-token")
        with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
            cfg.validate_prod(environment="prod", debug=False)
        with pytest.raises(RuntimeError, match="DEBUG"):
            SecurityConfig(metrics_token="secret-token").validate_prod(
                environment="prod", debug=True
            )
        with pytest.raises(RuntimeError, match="METRICS_TOKEN"):
            SecurityConfig().validate_prod(environment="prod", debug=False)

    def test_prod_accepts_safe_settings(self) -> None:
        SecurityConfig(
            cors_origins=["https://app.example"],
            cors_allow_credentials=True,
            metrics_token="secret-token",
            tls_enabled=True,
        ).validate_prod(environment="prod", debug=False)

    def test_dev_allows_wildcard_without_credentials(self) -> None:
        SecurityConfig(cors_origins=["*"]).validate_prod(environment="dev", debug=False)


class TestCORS:
    async def test_allowed_origin_gets_allow_origin(self) -> None:
        cfg = SecurityConfig(cors_origins=["https://app.example"], cors_allow_credentials=True)
        async with _client(_make_app(cfg)) as client:
            resp = await client.get("/health/live", headers={"Origin": "https://app.example"})
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == "https://app.example"
        assert resp.headers["access-control-allow-credentials"] == "true"
        assert "Origin" in resp.headers["vary"]

    async def test_disallowed_origin_gets_no_allow_origin(self) -> None:
        cfg = SecurityConfig(cors_origins=["https://app.example"])
        async with _client(_make_app(cfg)) as client:
            resp = await client.get("/health/live", headers={"Origin": "https://evil.example"})
        assert resp.status_code == 200
        assert "access-control-allow-origin" not in resp.headers

    async def test_preflight_handled_before_body_and_rate_limits(self) -> None:
        cfg = SecurityConfig(cors_origins=["https://app.example"], rate_limit_burst=1)
        redis = _FakeEvalRedis()
        async with _client(_make_app(cfg, redis=redis)) as client:
            resp = await client.options(
                "/search",
                headers={
                    "Origin": "https://app.example",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "X-API-Key, Content-Type",
                },
            )
        assert resp.status_code == 204
        assert resp.headers["access-control-allow-origin"] == "https://app.example"
        assert "POST" in resp.headers["access-control-allow-methods"]
        assert "X-API-Key" in resp.headers["access-control-allow-headers"]
        assert redis.calls == 0

    async def test_disallowed_preflight_has_no_allow_origin(self) -> None:
        cfg = SecurityConfig(cors_origins=["https://app.example"])
        async with _client(_make_app(cfg)) as client:
            resp = await client.options(
                "/search",
                headers={
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Method": "POST",
                },
            )
        assert resp.status_code == 204
        assert "access-control-allow-origin" not in resp.headers


class TestSecurityHeaders:
    async def test_baseline_headers_on_api_and_health(self) -> None:
        async with _client(_make_app(SecurityConfig())) as client:
            api = await client.post("/search", json={"query": "x"})
            health = await client.get("/health/live")
            metrics = await client.get("/metrics")
        for resp in (api, health, metrics):
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert resp.headers["x-frame-options"] == "DENY"
            assert resp.headers["referrer-policy"] == "no-referrer"
            assert "geolocation=()" in resp.headers["permissions-policy"]
            assert "strict-transport-security" not in resp.headers
            assert resp.headers["x-request-id"]

        assert api.headers["cache-control"] == "no-store"
        assert "cache-control" not in health.headers
        assert "cache-control" not in metrics.headers

    async def test_hsts_only_when_tls_enabled(self) -> None:
        cfg = SecurityConfig(tls_enabled=True, hsts_max_age_seconds=3600)
        async with _client(_make_app(cfg)) as client:
            resp = await client.get("/health/live")
        assert resp.headers["strict-transport-security"] == "max-age=3600"


class TestBodyLimit:
    async def test_content_length_exceeded_returns_413(self) -> None:
        cfg = SecurityConfig(max_request_body_bytes=64)
        async with _client(_make_app(cfg)) as client:
            resp = await client.post("/search", content=b"x" * 100)
        assert resp.status_code == 413
        assert resp.json()["detail"] == "Request body too large"
        assert resp.json()["request_id"]

    async def test_streaming_body_exceeded_returns_413(self) -> None:
        cfg = SecurityConfig(max_request_body_bytes=64)

        async def chunks() -> AsyncIterator[bytes]:
            yield b"a" * 40
            yield b"b" * 40

        async with _client(_make_app(cfg)) as client:
            resp = await client.post("/search", content=chunks())
        assert resp.status_code == 413
        assert resp.json()["detail"] == "Request body too large"

    async def test_body_and_auth_headers_never_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        cfg = SecurityConfig(max_request_body_bytes=16)
        with caplog.at_level(logging.DEBUG):
            async with _client(_make_app(cfg)) as client:
                await client.post(
                    "/search",
                    content=b"SUPER_SECRET_BODY_PAYLOAD",
                    headers={"Authorization": "Bearer SUPER_SECRET_TOKEN"},
                )
        assert "SUPER_SECRET_BODY_PAYLOAD" not in caplog.text
        assert "SUPER_SECRET_TOKEN" not in caplog.text


class TestRateLimiting:
    async def test_burst_exceeded_returns_429_with_headers(self) -> None:
        cfg = SecurityConfig(rate_limit_rps=1.0, rate_limit_burst=2)
        redis = _FakeEvalRedis()
        async with _client(_make_app(cfg, redis=redis)) as client:
            first = await client.post("/search", json={"query": "a"})
            second = await client.post("/search", json={"query": "b"})
            third = await client.post("/search", json={"query": "c"})
        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["detail"] == "Rate limit exceeded"
        assert third.json()["request_id"]
        assert int(third.headers["retry-after"]) >= 1
        assert third.headers["x-ratelimit-limit"] == "2"
        assert third.headers["x-ratelimit-remaining"] == "0"
        assert int(third.headers["x-ratelimit-reset"]) >= 0

    async def test_health_and_metrics_exempt_from_rate_limit(self) -> None:
        cfg = SecurityConfig(rate_limit_rps=0.001, rate_limit_burst=1)
        redis = _FakeEvalRedis()
        async with _client(_make_app(cfg, redis=redis)) as client:
            for _ in range(3):
                assert (await client.get("/health/live")).status_code == 200
                assert (await client.get("/metrics")).status_code == 200
        assert redis.calls == 0

    async def test_redis_failure_fail_open_allows_request(self) -> None:
        cfg = SecurityConfig(rate_limit_fail_open=True)
        async with _client(_make_app(cfg, redis=_FailingRedis())) as client:
            resp = await client.post("/search", json={"query": "a"})
        assert resp.status_code == 200

    async def test_redis_failure_fail_closed_returns_503(self) -> None:
        cfg = SecurityConfig(rate_limit_fail_open=False)
        async with _client(_make_app(cfg, redis=_FailingRedis())) as client:
            resp = await client.post("/search", json={"query": "a"})
        assert resp.status_code == 503
        assert resp.json()["detail"] == "Service temporarily unavailable"

    async def test_routes_and_tenants_have_independent_buckets(self) -> None:
        cfg = SecurityConfig(rate_limit_rps=0.001, rate_limit_burst=1)
        redis = _FakeEvalRedis()
        async with _client(_make_app(cfg, redis=redis)) as client:
            assert (await client.post("/search", json={"query": "a"})).status_code == 200
            assert (await client.post("/search", json={"query": "b"})).status_code == 429
            assert (await client.post("/search/click", json={"q": "a"})).status_code == 200
            assert (await client.post("/index", json={"q": "a"})).status_code == 200
        assert len(redis.state) == 3
