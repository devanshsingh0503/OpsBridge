"""Redis Streams consumer group, XAUTOCLAIM recovery, and ZSET retry scheduler."""

import time

from redis.asyncio import Redis
from redis.exceptions import ResponseError

# Atomically move due retry jobs from ZSET into Redis Stream so multiple workers never duplicate.
_PROMOTE_DUE_RETRIES_LUA = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[2])
for i, payload in ipairs(due) do
    redis.call('XADD', KEYS[2], '*', 'envelope', payload)
    redis.call('ZREM', KEYS[1], payload)
end
return #due
"""


async def ensure_consumer_group(redis_client: Redis, stream_name: str, group_name: str) -> None:
    """Create stream & consumer group idempotently."""
    try:
        await redis_client.xgroup_create(
            name=stream_name,
            groupname=group_name,
            id="0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def schedule_retry(
    redis_client: Redis,
    retry_zset_key: str,
    envelope_json: str,
    delay_seconds: float,
) -> None:
    """Schedule a failed job envelope for future promotion back to the main stream."""
    execute_at_ms = int((time.time() + max(delay_seconds, 0.1)) * 1000)
    await redis_client.zadd(retry_zset_key, {envelope_json: execute_at_ms})


async def promote_due_retries(
    redis_client: Redis,
    retry_zset_key: str,
    stream_name: str,
    *,
    batch_size: int = 50,
) -> int:
    """Promote all retries whose scheduled timestamp has elapsed."""
    now_ms = int(time.time() * 1000)
    moved = await redis_client.eval(  # type: ignore[misc]
        _PROMOTE_DUE_RETRIES_LUA,
        2,
        retry_zset_key,
        stream_name,
        now_ms,
        batch_size,
    )
    return int(moved)


async def claim_stale_messages_cursor(
    redis_client: Redis,
    stream_name: str,
    group_name: str,
    consumer_name: str,
    *,
    min_idle_ms: int = 60_000,
    start_id: str = "0-0",
    count: int = 10,
) -> tuple[str, list[tuple[str, dict[str, str]]]]:
    """Reclaim unacked messages via XAUTOCLAIM and return (next_start_id, messages)."""
    next_id, messages, *_ = await redis_client.xautoclaim(
        name=stream_name,
        groupname=group_name,
        consumername=consumer_name,
        min_idle_time=min_idle_ms,
        start_id=start_id,
        count=count,
    )
    return str(next_id), list(messages)


async def claim_stale_messages(
    redis_client: Redis,
    stream_name: str,
    group_name: str,
    consumer_name: str,
    *,
    min_idle_ms: int = 60_000,
    count: int = 10,
) -> list[tuple[str, dict[str, str]]]:
    """Reclaim unacked messages abandoned by crashed workers via XAUTOCLAIM."""
    _, messages = await claim_stale_messages_cursor(
        redis_client,
        stream_name,
        group_name,
        consumer_name,
        min_idle_ms=min_idle_ms,
        count=count,
    )
    return messages
