# OpsBridge — Multi-Tenant AI Integration, Triage & Reliability Engine

A production-grade customer deployment platform that ingests HMAC-verified third-party webhooks (GitHub, Stripe, Slack) with dual-key zero-downtime rotation, guarantees zero-loss/zero-duplicate processing via PostgreSQL `FORCE RLS` + transactional outbox + Redis Streams, triages incidents with grounded Hybrid RAG (`pgvector` + FTS RRF), live deploy correlation, and multi-channel dispatch (Slack, PagerDuty v2, GitHub Comments), and enforces quality with a 50-case CI eval gate and Next.js Ops Console.

## Project Documentation
- **Forward Deployed Engineer Case Study:** [docs/FDE_CASE_STUDY.md](docs/FDE_CASE_STUDY.md)
- **Pro Engineering & Interview Guide PDF:** [OpsBridge_Pro_Engineering_and_Interview_Guide.pdf](OpsBridge_Pro_Engineering_and_Interview_Guide.pdf)
- **Architecture Summary:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Customer Deployment Guide:** [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md)
- **100% Free Cloud Deploy Guide ($0/mo):** [docs/FREE_DEPLOY_GUIDE.md](docs/FREE_DEPLOY_GUIDE.md)
- **Prometheus Scrape & Alert Rules:** [infra/monitoring/prometheus.yml](infra/monitoring/prometheus.yml), [infra/monitoring/alerts.yml](infra/monitoring/alerts.yml)

## Quick Start (Local)

```powershell
# 1. Install Python workspace deps & run all unit tests + lint + typecheck
uv sync --all-packages
uv run ruff check .
uv run mypy packages/shared/opsbridge_shared
uv run mypy services/api/app
uv run mypy services/worker/app
uv run pytest packages/shared/tests -v
$env:PYTHONPATH="services/api"; uv run pytest services/api/tests -m "not integration" -v
$env:PYTHONPATH="services/worker"; uv run pytest services/worker/tests -m "not integration" -v

# 2. Run 50-case AI evaluation gate (deterministic mock mode, zero API cost)
$env:PYTHONPATH="services/worker"; uv run python evals/run_eval.py --provider mock

# 3. Start Next.js Ops Console (works with preview data even before backend runs!)
cd apps/web
npm install
npm run dev
```

## Full Stack With PostgreSQL (pgvector) + Redis (Docker Required)

```powershell
Copy-Item .env.example .env
docker compose -f infra/docker-compose.yml up -d postgres redis
uv run alembic -c packages/shared/alembic.ini upgrade head
uv run python -m opsbridge_shared.seed
$env:PYTHONPATH="services/worker"; uv run python -m app.rag.ingest
$env:PYTHONPATH="services/api"; uv run pytest services/api/tests -m integration -v
```
