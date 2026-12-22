"""Integration tests for Redis token-bucket rate limiting (PS-02).

Requires Docker (PostgreSQL + Redis + Qdrant via testcontainers). Uses the real
Redis container from ``wired_app``; only the security config is tightened.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
import redis.asyncio as aioredis

from app.api.middleware.security import get_rate_limiter, get_security_config
from app.config import SecurityConfig
from app.services.rate_limiter import RedisTokenBucketLimiter

pytestmark = [pytest.mark.slow, pytest.mark.integration]


def _tight_config(*, fail_open: bool = True) -> SecurityConfig:
    return SecurityConfig(
        rate_limit_enabled=True,
        rate_limit_rps=0.5,
        rate_limit_burst=2,
        rate_limit_fail_open=fail_open,
    )


class TestRedisRateLimit:
    async def test_search_burst_returns_429_and_refills(self, wired_app) -> None:
        wrapper, client = wired_app
        wrapper.dependency_overrides[get_security_config] = lambda: _tight_config()
        body = {"query": "hybrid search", "tenant_id": str(uuid4())}

        first = await client.post("/search", json=body)
        second = await client.post("/search", json=body)
        third = await client.post("/search", json=body)

        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["detail"] == "Rate limit exceeded"
        assert third.json()["request_id"]
        assert int(third.headers["retry-after"]) >= 1
        assert third.headers["x-ratelimit-limit"] == "2"
        assert third.headers["x-ratelimit-remaining"] == "0"
        assert "nosniff" == third.headers["x-content-type-options"]

        # 0.5 rps refills one token in ~2 s.
        await asyncio.sleep(2.2)
        recovered = await client.post("/search", json=body)
        assert recovered.status_code == 200

    async def test_health_endpoints_exempt(self, wired_app) -> None:
        wrapper, client = wired_app
        wrapper.dependency_overrides[get_security_config] = lambda: _tight_config()
        for _ in range(5):
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/health/ready")).status_code == 200

    async def test_redis_unavailable_fail_open(self, wired_app) -> None:
        wrapper, client = wired_app
        wrapper.dependency_overrides[get_security_config] = lambda: _tight_config(fail_open=True)
        broken_redis = aioredis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.05)
        wrapper.dependency_overrides[get_rate_limiter] = lambda: RedisTokenBucketLimiter(
            broken_redis, _tight_config(fail_open=True)
        )
        try:
            resp = await client.post("/search", json={"query": "hello", "tenant_id": str(uuid4())})
            assert resp.status_code == 200
        finally:
            await broken_redis.aclose()

    async def test_redis_unavailable_fail_closed(self, wired_app) -> None:
        wrapper, client = wired_app
        cfg = _tight_config(fail_open=False)
        wrapper.dependency_overrides[get_security_config] = lambda: cfg
        broken_redis = aioredis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.05)
        wrapper.dependency_overrides[get_rate_limiter] = lambda: RedisTokenBucketLimiter(
            broken_redis, cfg
        )
        try:
            resp = await client.post("/search", json={"query": "hello", "tenant_id": str(uuid4())})
            assert resp.status_code == 503
            assert resp.json()["detail"] == "Service temporarily unavailable"
        finally:
            await broken_redis.aclose()
