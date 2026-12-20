"""Prometheus metrics for webhook ingestion, security, and reliability."""

from prometheus_client import Counter, Gauge, Histogram

WEBHOOKS_RECEIVED_TOTAL = Counter(
    "opsbridge_webhooks_received_total",
    "Total webhooks accepted into durable ingestion",
    ["provider", "tenant_slug"],
)
WEBHOOKS_DEDUPLICATED_TOTAL = Counter(
    "opsbridge_webhooks_deduplicated_total",
    "Total duplicate webhooks suppressed idempotently",
    ["provider", "tenant_slug"],
)
HMAC_FAILURES_TOTAL = Counter(
    "opsbridge_hmac_failures_total",
    "Total webhooks rejected due to invalid signature or stale timestamp",
    ["provider", "tenant_slug", "reason"],
)
RATE_LIMITED_TOTAL = Counter(
    "opsbridge_rate_limited_total",
    "Total requests rejected by per-tenant rate limiter",
    ["tenant_slug"],
)
WEBHOOK_INGEST_LATENCY_SECONDS = Histogram(
    "opsbridge_webhook_ingest_latency_seconds",
    "Webhook ingestion request duration in seconds",
    ["provider"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)
QUEUE_DEPTH_GAUGE = Gauge(
    "opsbridge_queue_depth",
    "Current Redis stream length for pending triage jobs",
)
