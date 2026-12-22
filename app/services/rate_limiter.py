"""Distributed Redis token-bucket rate limiter (PS-02).

A single atomic Lua script keeps the token bucket consistent across API
replicas (no in-memory per-instance counters). When Redis is unavailable the
configured ``rate_limit_fail_open`` policy applies and the failure is counted
in Prometheus.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import redis.asyncio as aioredis
import redis.exceptions

from app.config import SecurityConfig
from app.observability.metrics import rate_limiter_failures_total

logger = logging.getLogger(__name__)

# KEYS[1]: bucket key; ARGV: burst, refill rps, now_ms, ttl_ms
# Returns {allowed (0|1), remaining (int), reset_ms (int), retry_after_ms (int)}
_LUA_TOKEN_BUCKET = """
local key = KEYS[1]
local burst = tonumber(ARGV[1])
local rps = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])

local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil or ts == nil then
    tokens = burst
    ts = now
end
local elapsed = math.max(0, now - ts) / 1000.0
tokens = math.min(burst, tokens + elapsed * rps)

local allowed = 0
local retry_after_ms = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    retry_after_ms = math.ceil((1 - tokens) / rps * 1000)
end

redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, ttl)
local reset_ms = math.ceil(now + (burst - tokens) / rps * 1000)
return {allowed, math.floor(tokens), reset_ms, retry_after_ms}
"""


class RateLimiterUnavailable(Exception):
    """Raised when Redis is down and ``rate_limit_fail_open`` is false."""


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of a token-bucket check (durations in whole seconds)."""

    allowed: bool
    limit: int
    remaining: int
    reset_after: int
    retry_after: int

    @property
    def headers(self) -> dict[str, str]:
        """Standard rate-limit response headers (``Retry-After`` only on 429)."""
        result = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
            "X-RateLimit-Reset": str(max(0, self.reset_after)),
        }
        if not self.allowed:
            result["Retry-After"] = str(max(1, self.retry_after))
        return result


class RedisTokenBucketLimiter:
    """Token bucket backed by a shared async Redis instance (PS-02)."""

    def __init__(self, redis_client: aioredis.Redis, config: SecurityConfig) -> None:
        self._redis = redis_client
        self._config = config

    async def acquire(self, bucket: str) -> RateLimitDecision:
        """Consume one token from ``bucket`` or report how long to wait."""
        burst = self._config.rate_limit_burst
        rps = self._config.rate_limit_rps
        now_ms = int(time.time() * 1000)
        ttl_ms = max(1000, int((burst / rps) * 1000))
        key = f"oriahs:ratelimit:{bucket}"

        try:
            raw = await self._redis.eval(
                _LUA_TOKEN_BUCKET,
                1,
                key,
                burst,
                rps,
                now_ms,
                ttl_ms,
            )
        except (redis.exceptions.RedisError, OSError) as exc:
            outcome = "fail_open" if self._config.rate_limit_fail_open else "fail_closed"
            rate_limiter_failures_total.labels(outcome=outcome).inc()
            logger.warning("Rate limiter Redis unavailable (%s)", outcome)
            if self._config.rate_limit_fail_open:
                return RateLimitDecision(
                    allowed=True, limit=burst, remaining=burst, reset_after=0, retry_after=0
                )
            raise RateLimiterUnavailable("Rate limiter backend unavailable") from exc

        allowed, remaining, reset_ms, retry_after_ms = (int(v) for v in raw)
        return RateLimitDecision(
            allowed=bool(allowed),
            limit=burst,
            remaining=remaining,
            reset_after=max(0, (reset_ms - now_ms + 999) // 1000),
            retry_after=max(0, (retry_after_ms + 999) // 1000),
        )
