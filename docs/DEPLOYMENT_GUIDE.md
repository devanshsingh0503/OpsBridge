# OpsBridge Enterprise Deployment & Customer Onboarding Guide

> [!TIP]
> Want to deploy 100% free ($0/month, no credit card) using **Neon + Redis Cloud + Hugging Face Spaces/Render + Vercel**? Follow [docs/FREE_DEPLOY_GUIDE.md](FREE_DEPLOY_GUIDE.md).

## 1. Prerequisites
- Docker Engine / Docker Compose v2 (or managed PostgreSQL 16 with `pgvector` + Redis 7+)
- TLS reverse proxy (Caddy / Nginx / AWS ALB) in front of `opsbridge-api` and `apps/web`
- Valid Fernet `SECRET_ENCRYPTION_KEY`, high-entropy `JWT_SECRET` (32+ chars), and `METRICS_AUTH_TOKEN` (16+ chars)

## 2. Production Environment Variables
Startup validation (`Settings.validate_runtime_security()`) refuses to boot in `staging` or `production` if dev defaults are left active.

| Variable | Purpose | Notes |
|---|---|---|
| `ENVIRONMENT` | `development` / `staging` / `production` | Enables strict security checks in `staging`/`production` |
| `DATABASE_ADMIN_URL` | Migration role URL | Used ONLY by Alembic & seed |
| `DATABASE_URL` | Non-superuser `opsbridge_app` URL | Required so Postgres `FORCE RLS` enforces tenant isolation |
| `REDIS_URL` | Redis Streams & rate limiter | Run Redis with `--appendonly yes --maxmemory-policy noeviction` |
| `SECRET_ENCRYPTION_KEY` | Fernet key encrypting tenant secrets | Store in AWS Secrets Manager / Vault |
| `JWT_SECRET` | HS256 signing key | 32+ chars; rotate carefully (or bump user `token_version`) |
| `COOKIE_SECURE` | HTTPS-only session/CSRF cookies | **Required `true` in production** |
| `CSRF_ENABLED` | Double-submit CSRF guard on cookies | Keep `true` in production |
| `METRICS_AUTH_TOKEN` | Bearer token guarding `/metrics` | **Required >=16 chars in production**; Caddy excludes `/metrics` publicly |
| `LLM_PROVIDER` / `LLM_MODEL` | `gemini` (`gemini-3.5-flash-lite`), `openai`, `anthropic` | Missing key fails fast in `staging`/`production` |
| `EMBEDDING_MODEL` | `gemini-embedding-001` or `text-embedding-3-small` | Changing model triggers idempotent re-embedding |
| `DRY_RUN_SIDE_EFFECTS` | Safety toggle for Slack/PagerDuty/GitHub dispatch | Set `false` only after staging verification |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Optional OTLP/HTTP trace collector URL | e.g. `http://tempo:4318/v1/traces` |

## 3. Onboarding a New Customer Tenant
1. Provision tenant row (`slug`, `name`, `plan`, `rate_limit_rpm`) and admin user (`argon2` password hash, `role='admin'`).
2. Rotate/store customer webhook signing secrets (`github`, `stripe`, `slack`) and optional outbound credentials (`pagerduty` routing key, `github_api` PAT) via `POST /api/v1/settings/integrations/{provider}/rotate` (zero-downtime `grace_hours` overlap supported).
3. Configure outbound `slack_webhook_url`, `oncall_webhook_url`, and `github_repo` via `PUT /api/v1/settings/tenant` (SSRF-validated).
4. Provide customer webhook URLs:
   - GitHub: `https://<host>/webhooks/github/<tenant_slug>` (`issues`, `workflow_run`, `deployment_status`, `secret_scanning_alert`)
   - Stripe: `https://<host>/webhooks/stripe/<tenant_slug>` (`payment_intent.payment_failed`, `charge.failed`)
   - Slack: `https://<host>/webhooks/slack/<tenant_slug>`
5. Index customer Markdown runbooks via `POST /api/v1/runbooks` or `services/worker/app/rag/ingest.py`.

## 4. Monitoring, Alerts & Runbook
- Start optional Prometheus scraping (`docker compose -f infra/docker-compose.yml --profile monitoring up -d`) configured via [prometheus.yml](../infra/monitoring/prometheus.yml) and [alerts.yml](../infra/monitoring/alerts.yml).
- **Alert on `OpsBridgeHighHMACFailureRate`:** verify customer dual-key rotation grace window or host NTP clock skew (>300s).
- **Alert on `OpsBridgeQueueBacklogHigh`:** scale `opsbridge-worker` replicas (consumer group auto-balances) or raise `WORKER_CONCURRENCY`.
- **DLQ recovery:** inspect `error_type` and `stack_trace` in `/dlq`; fix upstream issue first, then click **Replay** or **Discard** (atomic & audit-logged).
