# Redis OOM Eviction & `OOM command not allowed`

## Symptoms
- Worker or API throws `OOM command not allowed when used memory > 'maxmemory'`.
- Redis Streams `XADD` fails, causing transactional outbox rows to pile up in `pending`.
- Rate limiter fails open and logs `rate_limit_redis_unavailable_failing_open`.

## Likely Root Causes
- `maxmemory-policy` set incorrectly or unbounded stream/cache keys without TTL.
- Large raw webhook payloads stored directly inside Redis instead of PostgreSQL.
- Consumer group outage leaving millions of unacknowledged PEL entries.

## Immediate Mitigation
1. Confirm `used_memory_human` vs `maxmemory` via `INFO memory`.
2. Ensure `--maxmemory-policy noeviction` is active so stream jobs are never silently dropped.
3. Trim acknowledged stream entries safely (`XTRIM opsbridge:jobs MAXLEN ~ 100000`) and clear stale cache prefixes.
4. Verify worker outbox sweeper drains all pending Postgres `outbox_events` once writes succeed.

## Severity & Escalation
- Default severity: **P0** if `XADD` is blocked across production tenants.
- Escalate to Infrastructure On-Call.
