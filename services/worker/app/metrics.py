"""Prometheus metrics for OpsBridge async worker throughput, AI usage, and reliability."""

from prometheus_client import Counter, Gauge, Histogram

WORKER_JOBS_PROCESSED_TOTAL = Counter(
    "opsbridge_worker_jobs_processed_total",
    "Total worker stream jobs processed by outcome",
    ["provider", "outcome"],
)
WORKER_JOB_DURATION_SECONDS = Histogram(
    "opsbridge_worker_job_duration_seconds",
    "End-to-end worker job duration in seconds",
    ["provider"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 25.0, 60.0),
)
WORKER_IN_FLIGHT_JOBS = Gauge(
    "opsbridge_worker_in_flight_jobs",
    "Current number of jobs executing concurrently in this worker",
)
WORKER_LLM_REQUESTS_TOTAL = Counter(
    "opsbridge_worker_llm_requests_total",
    "Total AI triage runs by provider, model, and status",
    ["provider", "model", "status"],
)
WORKER_LLM_TOKENS_TOTAL = Counter(
    "opsbridge_worker_llm_tokens_total",
    "Total LLM tokens consumed by worker",
    ["model", "token_type"],
)
WORKER_LLM_COST_USD_TOTAL = Counter(
    "opsbridge_worker_llm_cost_usd_total",
    "Cumulative LLM spend in USD tracked by worker",
    ["model"],
)
WORKER_DLQ_ROUTED_TOTAL = Counter(
    "opsbridge_worker_dlq_routed_total",
    "Total jobs routed to Dead-Letter Queue",
    ["provider", "error_type"],
)
WORKER_OUTBOX_SWEPT_TOTAL = Counter(
    "opsbridge_worker_outbox_swept_total",
    "Total stale outbox events published by worker sweeper",
)
