# OpsBridge Architecture Overview

## End-to-End Request Lifecycle
1. **Webhook Ingress (`FastAPI`):** Reads bounded raw bytes (`<=1 MiB`), applies pre-DB slug flood protection and per-tenant Redis Lua RPM limits (using short-TTL Redis tenant metadata caching), loads active non-expired Fernet-encrypted secrets, and verifies constant-time HMAC (`verify_webhook_signature_any` supporting dual-key overlap rotation + ±300s timestamp tolerance for Stripe/Slack).
2. **Idempotent Durable Write (`PostgreSQL + FORCE RLS`):** Inside a single `set_config('app.current_tenant_id', ..., true)` transaction:
   - `INSERT INTO webhooks ... ON CONFLICT DO NOTHING` (with redacted headers and scrubbed credential fields)
   - `INSERT INTO outbox_events (status='pending')`
   - `INSERT INTO trace_spans (span_name='gateway.ingest')` (preserving W3C `traceparent` if present)
   - `INSERT INTO deployments` automatically when GitHub `deployment`, `deployment_status`, or `workflow_run` events arrive
3. **Fast Path + Outbox Safety Net (`Redis Streams`):** Best-effort `XADD` to `opsbridge:jobs` marks the outbox event `published`. If Redis blips, the worker's RLS-safe per-tenant outbox sweeper (`FOR UPDATE SKIP LOCKED`) publishes stale rows automatically.
4. **Reliable Concurrent Worker (`services/worker`):** Runs bounded concurrent consumers (`WORKER_CONCURRENCY`) with PEL backpressure, `XAUTOCLAIM` cursor recovery, `RetryableJobError`/`PermanentJobError` classification, AWS-style full-jitter exponential backoff via Redis ZSET Lua promotion, idempotent DLQ routing/replay (`dlq_items` + `opsbridge:dlq`), periodic RLS-safe table retention pruning, and HTTP `/health`, `/ready`, `/metrics` probes on `:8001`.
5. **Hybrid RAG (`pgvector` + `tsvector` + RRF):** Heading-aware Markdown chunks embedded via `gemini-embedding-001` (`outputDimensionality=1536`, L2-normalized) or `OpenAI` and queried via HNSW cosine similarity + PostgreSQL GIN full-text search fused with Reciprocal Rank Fusion (`k=60`). Tracked `embedding_model` prevents silent vector-space drift.
6. **Grounded AI Triage & Multi-Channel Dispatch:**
   - Untrusted payloads are delimited inside `<untrusted_event_data>`.
   - Native multi-turn tool calling across `GeminiProvider` (preserving `thoughtSignature`), `OpenAIProvider`, `AnthropicProvider`, and `MockLLMProvider` executes strictly tenant-bound read-only tools (`search_runbook`, live `get_recent_deploy`, `check_sla`) **outside** open DB transactions.
   - Server-side guards strip hallucinated chunk UUIDs, cap ungrounded confidence, and mandate human approval (`awaiting_approval`) for `P0`/`P1`, low confidence, or mutating actions (`page_oncall`, `comment_github`, `escalate_human`).
   - Approved/automated actions dispatch outside DB transactions via Slack Incoming Webhooks, PagerDuty Events API v2, or GitHub Issues/PR Comments API (SSRF-guarded).
7. **Control Plane & Observability (`Next.js` + Prometheus + OTLP):** Engineers inspect live incident feeds, trace waterfalls, DLQ stack traces/replay/discard, eval history, encrypted credentials, deployments, and audit logs behind HttpOnly JWT + double-submit CSRF + RBAC. Optional W3C `traceparent` + async OTLP/HTTP export (`OTEL_EXPORTER_OTLP_ENDPOINT`) and Prometheus alert rules ([alerts.yml](infra/monitoring/alerts.yml)) complete production ops visibility.
8. **CI Eval Gate (`evals/`):** 50 golden incidents across 5 buckets (`outage`, `noise`, `ambiguous`, `exact_code`, `adversarial`) supporting offline Hybrid RRF and live `--pg-rag` `pgvector` evaluation.
