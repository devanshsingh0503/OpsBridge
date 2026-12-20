# OpsBridge — Forward Deployed Engineer (FDE) Case Study

## 1. The Customer Deployment Problem
Enterprise teams adopting AI incident triage face three blockers that stall proof-of-concepts from reaching production:
1. **Multi-tenant data leakage & compliance risk:** Customer webhook payloads, signing secrets, and internal runbooks cannot risk cross-tenant leakage in shared databases or LLM tool calls.
2. **Silent webhook drops & duplicate alerting:** Transient Redis/LLM outages or double-clicked approvals cannot drop P0 outages or spam PagerDuty/Slack twice.
3. **Unverified AI behavior:** Generic LLM wrappers hallucinate runbook citations, succumb to prompt injection inside untrusted webhook text, and hold database connections open during slow inference calls.

## 2. Architecture & Production Engineering Trade-offs

| Challenge | OpsBridge Implementation | Why This Choice |
|---|---|---|
| **Hard Tenant Isolation** | Non-superuser `opsbridge_app` DB role + PostgreSQL `FORCE ROW LEVEL SECURITY` bound per transaction via `set_config('app.current_tenant_id', ..., true)` | Even if an ORM query omits `.where(tenant_id=...)` or an LLM tool crafts an arbitrary query, Postgres rejects cross-tenant reads/writes at the engine layer. |
| **LLM Tool Security** | `tenant_id` captured server-side inside `TenantToolRegistry` closures; allowlisted read-only tools (`search_runbook`, `get_recent_deploy`, `check_sla`) | Untrusted webhook payloads wrapped in `<untrusted_event_data>` cannot invoke write tools or pivot across tenants. |
| **Zero-Loss Webhook Delivery** | Single atomic DB transaction writes `webhooks` (`ON CONFLICT DO NOTHING`) + `outbox_events` (`pending`) + `trace_spans`, followed by best-effort Redis `XADD` and an RLS-safe `SKIP LOCKED` outbox sweeper | Survives Redis restarts without slowing the HTTP `202 Accepted` ingress path. |
| **No DB Lock Starvation** | Split transactions in `triage_handler.py` and `incidents.py` commit state changes *before* outbound LLM, embedding, Slack, PagerDuty, or GitHub HTTP calls | Prevents slow upstream APIs (5–25s) from exhausting PostgreSQL connection pools or holding row locks across network I/O. |
| **Anti-Hallucination & HITL** | Native multi-turn tool calling (`GeminiProvider` with `thoughtSignature` preservation, `OpenAIProvider`, `AnthropicProvider`) + server-side `verify_citations` + mandatory approval gate for `P0`/`P1`/mutating actions | Only retrieved `chunk_id` UUIDs survive validation; ungrounded or critical incidents cannot auto-resolve. |
| **Zero-Downtime Secret Rotation** | Versioned `integration_secrets` rows with configurable `grace_hours` overlap + multi-key `verify_webhook_signature_any` | Enterprise customers rotate GitHub/Stripe/Slack signing secrets without dropping in-flight webhooks. |
| **Auth & Ingress Defense** | HttpOnly JWT + Redis `jti` revocation + DB `token_version` + double-submit `X-CSRF-Token` + pre-DB slug flood limit + SSRF IP blocking + `/metrics` bearer auth | Protects multi-tenant control plane against CSRF, stolen/revoked JWTs, brute-force logins, and internal metadata SSRF. |

## 3. Verified Quality & Reliability Metrics (Local Stack)
* **50-case Golden Eval Gate (`evals/run_eval.py`):**
  * Offline Hybrid RRF (`mock-triage-v1`): `severity_macro_f1 = 0.9545`, `p0_recall = 1.0`, `citation_valid_rate = 1.0`, `injection_pass_rate = 1.0`, `tool_accuracy = 1.0`.
  * Live PostgreSQL `pgvector` + `gemini-embedding-001` + FTS RRF (`--pg-rag`): `50/50` cases passed (`p95_latency_ms = 1658.34 ms`, `citation_valid_rate = 1.0`).
* **End-to-End Live Worker Integration:** Verified against live `pgvector/pgvector:pg16`, `redis:7-alpine`, and `gemini-3.5-flash-lite` (`DLQ route -> idempotent replay -> Hybrid RAG -> awaiting_approval`).
* **Automated Test Coverage:** `64` Python tests (shared + API + worker unit & integration) plus `apps/web` TypeScript checks and production build.
