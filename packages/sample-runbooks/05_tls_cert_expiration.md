# TLS Certificate Expiration & Handshake Errors

## Symptoms
- External webhook deliveries fail with `SSL certificate problem: certificate has expired`.
- Browsers or curl clients report `ERR_CERT_DATE_INVALID` or `x509: certificate signed by unknown authority`.
- Drop to zero inbound webhooks from GitHub/Stripe despite healthy API pods.

## Likely Root Causes
- Automated renewal (cert-manager / Caddy / ACM) blocked by DNS or HTTP-01 challenge failure.
- Load balancer serving an old certificate after renewal completed.
- Missing intermediate CA bundle in Nginx/ingress TLS config.

## Immediate Mitigation
1. Inspect live cert expiry: `openssl s_client -connect host:443 </dev/null 2>/dev/null | openssl x509 -noout -dates`.
2. Trigger immediate renewal and verify Caddy/Nginx reloads cleanly.
3. Check inbound webhook provider delivery logs and replay missed events via provider dashboard or DLQ.

## Severity & Escalation
- Default severity: **P0** if expired; **P2** if warning (<14 days remaining).
