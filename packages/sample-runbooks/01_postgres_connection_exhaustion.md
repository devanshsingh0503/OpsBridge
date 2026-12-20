# Postgres Connection Pool Exhaustion (FATAL 53300)

## Symptoms
- API endpoints return `500` or `503` with `remaining connection slots are reserved for non-replication superuser connections`.
- PostgreSQL error code `FATAL 53300` or `too many clients already`.
- Spike in `pg_stat_activity` count nearing `max_connections`.

## Likely Root Causes
- Traffic surge opening more concurrent requests than PgBouncer or SQLAlchemy pool allows.
- Long-running idle-in-transaction queries holding connections after a bad deploy.
- Worker replica autoscaling multiplying `pool_size * replicas` beyond database limit.

## Immediate Mitigation
1. Inspect active connections: `SELECT state, count(*) FROM pg_stat_activity GROUP BY state;`.
2. Terminate idle-in-transaction sessions older than 5 minutes.
3. Verify PgBouncer transaction pooling is enabled and temporarily lower app `pool_size`.
4. Roll back the most recent deploy if connection leaks started immediately after release.

## Severity & Escalation
- Default severity: **P0** if affecting checkout/auth across >5% of requests; **P1** if degraded on background jobs only.
- Page the Database / Platform On-Call immediately.
