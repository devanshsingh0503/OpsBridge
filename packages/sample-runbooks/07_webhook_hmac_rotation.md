# Webhook HMAC Signature Failures & Secret Rotation

## Symptoms
- Spike in `opsbridge_hmac_failures_total` with reason `signature_mismatch` or `timestamp_expired`.
- External providers show `401 Unauthorized` delivery attempts.
- Clock skew causes valid Stripe/Slack payloads to exceed ±300s replay window.

## Likely Root Causes
- Customer rotated signing secret on GitHub/Stripe/Slack without updating OpsBridge.
- Middleware or proxy modified raw JSON request body before FastAPI read `await request.body()`.
- NTP clock drift exceeding 5 minutes on API host.

## Immediate Mitigation
1. Inspect Prometheus metric labels (`provider`, `tenant_slug`, `reason`).
2. For `timestamp_expired`, verify host clock sync (`timedatectl status` / NTP).
3. For `signature_mismatch`, confirm tenant secret hint matches provider dashboard and rotate safely.
4. Once fixed, trigger webhook redelivery from provider dashboard (idempotency prevents duplicates).

## Severity & Escalation
- Default severity: **P1** for production tenant outage; **P2** for staging/sandbox tenant.
