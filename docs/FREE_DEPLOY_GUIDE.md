# OpsBridge 100% Free Cloud Deployment Guide ($0/month, No Credit Card)

Deploy the entire OpsBridge stack publicly over HTTPS with **zero monthly cost** and **no credit card required** using four free-tier services:

| Component | Free Provider | Key Details |
|---|---|---|
| **PostgreSQL + `pgvector`** | [Neon](https://neon.tech) | Free Postgres 16 + `pgvector` extension + `FORCE RLS` support |
| **Redis Streams** | [Redis Cloud](https://redis.io/try-free/) | Free 30 MB managed Redis without monthly command-count caps |
| **API + Worker (Docker)** | [Hugging Face Spaces](https://huggingface.co/spaces) *(Docker SDK, 16 GB RAM)* or [Render Free](https://render.com) | Single container running FastAPI + Worker together via [`infra/Dockerfile.free`](../infra/Dockerfile.free) & [`infra/start_all_in_one.py`](../infra/start_all_in_one.py) |
| **Next.js Ops Console** | [Vercel](https://vercel.com) *(Hobby)* | Same-origin `/api/*` & `/webhooks/*` rewrites keep `HttpOnly` + `SameSite=Lax` + CSRF cookies working seamlessly |

---

## Step 1: Provision Free PostgreSQL (`pgvector`) on Neon

1. Sign in to [neon.tech](https://neon.tech) (GitHub login, no card required) and create a project (`opsbridge`, **Postgres 16**).
2. Copy the **Direct connection** string (`postgresql://neondb_owner:<pw>@ep-xxx.aws.neon.tech/neondb?sslmode=require`).
   - OpsBridge's [`normalize_asyncpg_url`](../packages/shared/opsbridge_shared/db.py) automatically converts `postgresql://...sslmode=require&channel_binding=require` to `asyncpg`-compatible `postgresql+asyncpg://...ssl=require`.
3. Create a strong password (`<APP_DB_PASS>`) for the non-superuser RLS runtime role `opsbridge_app` (`NOSUPERUSER NOBYPASSRLS`):
   - `DATABASE_ADMIN_URL` = your `neondb_owner` URL (`postgresql://neondb_owner:...`)
   - `DATABASE_URL` = same host/db, user `opsbridge_app`, password `<APP_DB_PASS>` (`postgresql+asyncpg://opsbridge_app:<APP_DB_PASS>@ep-xxx.aws.neon.tech/neondb?ssl=require`)
   - *(Note: If your managed DB restricts `CREATE ROLE` in SQL, create the `opsbridge_app` role once in Neon Console -> **Roles**, then `bootstrap_db` will automatically handle all grants.)*

---

## Step 2: Provision Free Redis Streams on Redis Cloud

1. Create a free account on [Redis Cloud](https://redis.io/try-free/) (no credit card) and provision a **Free 30 MB** subscription/database.
2. Copy the public endpoint + password and format:
   - `REDIS_URL=redis://default:<REDIS_PASSWORD>@<REDIS_HOST>:<REDIS_PORT>` *(or `rediss://...` if TLS is enabled on your subscription)*.

> [!TIP]
> Avoid command-metered serverless Redis tiers for 24/7 workers unless tuned heavily, and set `OUTBOX_SWEEP_INTERVAL_SECONDS=360` + `DB_POOL_SIZE=3` + `DB_MAX_OVERFLOW=5` on Neon Free so Neon auto-suspends compute when no webhooks arrive.

---

## Step 3: Generate Production Secrets Locally

Run locally to generate fresh production keys (never reuse `.env.example` defaults in `ENVIRONMENT=production`):

```powershell
# SECRET_ENCRYPTION_KEY (Fernet):
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# JWT_SECRET (64 hex chars) & METRICS_AUTH_TOKEN (32 hex chars):
uv run python -c "import secrets; print('JWT_SECRET=' + secrets.token_hex(32)); print('METRICS_AUTH_TOKEN=' + secrets.token_hex(16))"
```

---

## Step 4: Deploy Combined API + Worker (Hugging Face Spaces OR Render Free)

### Option A — Hugging Face Docker Space *(Recommended: 2 vCPU / 16 GB RAM Free)*
1. Create a new **Space** on Hugging Face -> choose **Docker** SDK (blank template), e.g., `https://huggingface.co/spaces/<hf-user>/opsbridge-api`.
2. Push OpsBridge code to your Space repository with `infra/Dockerfile.free` copied as root `Dockerfile`:
   ```powershell
   git clone https://huggingface.co/spaces/<hf-user>/opsbridge-api hf-space
   Copy-Item pyproject.toml, uv.lock, .dockerignore hf-space/
   Copy-Item infra/Dockerfile.free hf-space/Dockerfile
   New-Item -ItemType Directory -Force hf-space/infra | Out-Null
   Copy-Item infra/start_all_in_one.py hf-space/infra/
   Copy-Item -Recurse packages, services, evals hf-space/
   cd hf-space
   git add . && git commit -m "Deploy OpsBridge API + Worker" && git push
   ```
3. In your HF Space **Settings -> Variables and secrets**, add:
   - **Secrets:**
     - `DATABASE_ADMIN_URL`
     - `DATABASE_URL`
     - `REDIS_URL`
     - `SECRET_ENCRYPTION_KEY`
     - `JWT_SECRET`
     - `METRICS_AUTH_TOKEN`
     - `GEMINI_API_KEY` *(required in `ENVIRONMENT=production` when `LLM_PROVIDER=gemini`; or set `LLM_PROVIDER=mock` for zero-API-key demos)*
     - `SEED_DEFAULT_ADMIN_PASSWORD` / `SEED_DEFAULT_ENGINEER_PASSWORD` / `SEED_DEFAULT_VIEWER_PASSWORD` *(set strong custom passwords before first boot!)*
   - **Variables:**
     - `ENVIRONMENT=production`
     - `COOKIE_SECURE=true`
     - `CSRF_ENABLED=true`
     - `PORT=7860`
     - `AUTO_BOOTSTRAP=true`
     - `AUTO_MIGRATE=true`
     - `AUTO_SEED=true`
     - `AUTO_INGEST=true`
     - `DB_POOL_SIZE=3`
     - `DB_MAX_OVERFLOW=5`
     - `OUTBOX_SWEEP_INTERVAL_SECONDS=360`
     - `RETENTION_SWEEP_INTERVAL_SECONDS=86400`
     - `DRY_RUN_SIDE_EFFECTS=true` *(set `false` once Slack/GitHub/PagerDuty URLs are configured)*
     - `CORS_ORIGINS=["http://localhost:3000"]` *(we will update this to your Vercel URL in Step 6)*
4. Once the Space shows **Running**, verify `https://<hf-user>-opsbridge-api.hf.space/health` and `/ready` return `200 OK`.

### Option B — Render Free Web Service *(No Repo Copying Needed)*
1. In Render -> **New Web Service** -> connect your GitHub repo.
2. Set **Language**: `Docker` and **Dockerfile Path**: `infra/Dockerfile.free`.
3. Add the exact same Secrets/Variables above (`PORT` is automatically set by Render; keep `WORKER_HEALTH_PORT=8001`).

---

## Step 5: Deploy Next.js Ops Console on Vercel

1. Import your GitHub repository in [Vercel](https://vercel.com) (`New Project`, no card required).
2. Under **Configure Project**:
   - **Root Directory:** `apps/web`
   - **Framework Preset:** `Next.js`
3. Add **Environment Variables** in Vercel:
   - `NEXT_PUBLIC_API_URL` = `/`
   - `BACKEND_INTERNAL_URL` = `https://<hf-user>-opsbridge-api.hf.space` *(no trailing slash)*
4. Click **Deploy** and note your Vercel URL (e.g., `https://opsbridge-web.vercel.app`).

---

## Step 6: Finish Wiring CORS & Verify Production

1. Go back to your HF Space / Render environment variables and set:
   ```text
   CORS_ORIGINS=["https://opsbridge-web.vercel.app"]
   ```
   *(Replace with your exact Vercel domain; restart/redeploy the Space once.)*
2. Optionally set `AUTO_SEED=false` and `AUTO_INGEST=false` after the initial boot completes cleanly.
3. *(Optional)* Populate the **Eval Benchmarks (`/evals`)** tab against your Neon database from your local machine:
   ```powershell
   $env:DATABASE_URL="postgresql+asyncpg://opsbridge_app:<APP_DB_PASS>@ep-xxx.aws.neon.tech/neondb?ssl=require"
   $env:PYTHONPATH="services/worker"
   uv run python evals/run_eval.py --provider mock --pg-rag --save-db
   ```
4. Open `https://opsbridge-web.vercel.app/login`, sign in as `admin@acme-prod.example` using your custom `SEED_DEFAULT_ADMIN_PASSWORD`, check the green `API LIVE` badge, rotate a webhook secret in **Settings & RBAC**, and test a real GitHub repository webhook pointing at:
   `https://<hf-user>-opsbridge-api.hf.space/webhooks/github/acme-prod`
