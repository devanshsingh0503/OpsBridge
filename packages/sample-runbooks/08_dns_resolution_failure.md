# DNS Resolution Failure (`ENOTFOUND` / `SERVFAIL`)

## Symptoms
- Outbound calls to Postgres, Redis, Stripe, or LLM APIs fail with `Temporary failure in name resolution` or `ENOTFOUND`.
- Sudden spike in worker retries across multiple unrelated integrations.

## Likely Root Causes
- CoreDNS / kube-dns pod outage or misconfigured VPC resolver.
- Recent DNS record edit with broken TTL or missing CNAME target.
- Exhausted UDP conntrack table on host node.

## Immediate Mitigation
1. Test resolution from inside affected container (`getent hosts api.stripe.com`).
2. Check CoreDNS/VPC resolver health and restart stalled DNS pods.
3. Keep jobs retrying with full jitter until DNS recovers; do not manually discard retryable failures.

## Severity & Escalation
- Default severity: **P0** if affecting core DB/Redis hostnames; **P1** if affecting single external webhook target.
