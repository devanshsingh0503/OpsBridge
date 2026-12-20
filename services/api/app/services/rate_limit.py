"""Atomic per-tenant sliding-window rate limiter backed by Redis Lua."""

import time
from dataclasses import dataclass

from redis.asyncio import Redis

from opsbridge_shared.logging import get_logger

logger = get_logger(__name__)

# Atomic fixed-window counter per minute bucket (fast, deterministic, zero race conditions).
_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
local ttl = redis.call('TTL', KEYS[1])
return {current, ttl}
"""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int


async def check_rate_limit(
    redis_client: Redis,
    tenant_slug: str,
    limit_rpm: int,
    *,
    window_seconds: int = 60,
) -> RateLimitResult:
    """Enforce per-tenant RPM limit. Fails open on Redis blip so durable outbox isn't blocked."""
    bucket = int(time.time() // window_seconds)
    key = f"opsbridge:rl:{tenant_slug}:{bucket}"
    try:
        current, ttl = await redis_client.eval(_RATE_LIMIT_LUA, 1, key, window_seconds + 5)  # type: ignore[misc]
        current_int = int(current)
        ttl_int = max(int(ttl), 1)
        if current_int > limit_rpm:
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=ttl_int)
        return RateLimitResult(
            allowed=True,
            remaining=max(limit_rpm - current_int, 0),
            retry_after_seconds=0,
        )
    except Exception:
        logger.warning("rate_limit_redis_unavailable_failing_open", tenant_slug=tenant_slug)
        return RateLimitResult(allowed=True, remaining=limit_rpm, retry_after_seconds=0)
