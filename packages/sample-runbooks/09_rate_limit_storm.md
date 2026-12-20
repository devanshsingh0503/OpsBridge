# Third-Party API Rate Limit Storm (`429 Too Many Requests`)

## Symptoms
- Elevated `429 Too Many Requests` responses from GitHub, Slack, or LLM provider APIs.
- Worker retry ZSET (`opsbridge:retry_zset`) grows rapidly.
- Triage latency P95 increases significantly.

## Likely Root Causes
- Retry loop without exponential backoff/jitter causing thundering herd.
- Burst of noisy webhooks triggering redundant LLM calls for low-value events.
- Shared API key hitting org-wide quota during load test or deployment storm.

## Immediate Mitigation
1. Honor `Retry-After` headers and verify full-jitter backoff is enabled.
2. Temporarily reduce worker concurrency or enable stricter per-tenant RPM caps.
3. Check for noisy bot/healthcheck loops generating junk webhook volume.
4. Keep fallback triage active so incidents are still recorded even if LLM quota is exhausted.

## Severity & Escalation
- Default severity: **P2** if delays remain within SLA; **P1** if P0 triage is blocked.
