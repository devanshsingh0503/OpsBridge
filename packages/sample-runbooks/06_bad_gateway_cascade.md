# 502 Bad Gateway & Upstream Timeout Cascade

## Symptoms
- Reverse proxy/CDN returns `502 Bad Gateway` or `504 Gateway Timeout`.
- Uvicorn workers stop responding or restart under memory pressure.
- Latency P95 climbs sharply before requests time out.

## Likely Root Causes
- Blocking synchronous I/O inside an async FastAPI endpoint stalling the event loop.
- Slow downstream API calls (LLM/Slack/GitHub) executed without strict timeouts.
- Exhausted upstream keepalive connections or container OOM kill during burst traffic.

## Immediate Mitigation
1. Check container restart counts and exit codes (`137` indicates OOMKilled).
2. Confirm external HTTP clients enforce explicit connect/read timeouts.
3. Scale API replicas horizontally and verify load balancer healthchecks target `/health` vs `/ready`.
4. Shed non-critical traffic via per-tenant rate limits if saturation persists.

## Severity & Escalation
- Default severity: **P0** if >10% 5xx across tenants; **P1** if localized to one region/service.
