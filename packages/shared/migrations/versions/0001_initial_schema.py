"""Initial OpsBridge multi-tenant schema with pgvector, FTS, and PostgreSQL RLS.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "users",
    "integration_secrets",
    "webhooks",
    "outbox_events",
    "incidents",
    "runbooks",
    "runbook_chunks",
    "dlq_items",
    "trace_spans",
    "audit_logs",
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto;")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    op.get_bind().exec_driver_sql(
        """
        DO $migration$
        BEGIN
        CREATE TABLE tenants (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            slug            VARCHAR(64) NOT NULL UNIQUE,
            name            VARCHAR(200) NOT NULL,
            plan            VARCHAR(32) NOT NULL DEFAULT 'free'
                            CHECK (plan IN ('free', 'pro', 'enterprise')),
            rate_limit_rpm  INT NOT NULL DEFAULT 120,
            config_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE users (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            email           VARCHAR(320) NOT NULL,
            password_hash   TEXT NOT NULL,
            role            VARCHAR(32) NOT NULL
                            CHECK (role IN ('admin', 'engineer', 'viewer')),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, email)
        );

        CREATE TABLE integration_secrets (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            provider        VARCHAR(32) NOT NULL
                            CHECK (provider IN ('github', 'stripe', 'slack')),
            secret_enc      BYTEA NOT NULL,
            secret_hint     VARCHAR(32) NOT NULL,
            key_version     INT NOT NULL DEFAULT 1,
            active          BOOLEAN NOT NULL DEFAULT true,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, provider)
        );

        CREATE TABLE webhooks (
            id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id             UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            provider              VARCHAR(32) NOT NULL
                                  CHECK (provider IN ('github', 'stripe', 'slack')),
            external_delivery_id  VARCHAR(256) NOT NULL,
            event_type            VARCHAR(128) NOT NULL,
            signature_valid       BOOLEAN NOT NULL,
            raw_headers           JSONB NOT NULL,
            raw_payload           JSONB NOT NULL,
            trace_id              UUID NOT NULL,
            status                VARCHAR(32) NOT NULL DEFAULT 'received'
                                  CHECK (status IN (
                                      'received','queued','processing','processed','failed','dlq'
                                  )),
            attempts              INT NOT NULL DEFAULT 0,
            received_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at          TIMESTAMPTZ,
            UNIQUE (tenant_id, provider, external_delivery_id)
        );
        CREATE INDEX idx_webhooks_tenant_status ON webhooks (tenant_id, status, received_at DESC);

        CREATE TABLE outbox_events (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            webhook_id      UUID NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
            trace_id        UUID NOT NULL,
            stream_name     VARCHAR(128) NOT NULL DEFAULT 'opsbridge:jobs',
            payload         JSONB NOT NULL,
            status          VARCHAR(32) NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'published')),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            published_at    TIMESTAMPTZ
        );
        CREATE INDEX idx_outbox_pending ON outbox_events (created_at) WHERE status = 'pending';

        CREATE TABLE incidents (
            id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id             UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            webhook_id            UUID NOT NULL UNIQUE REFERENCES webhooks(id),
            trace_id              UUID NOT NULL,
            title                 VARCHAR(300) NOT NULL,
            status                VARCHAR(32) NOT NULL DEFAULT 'pending_triage'
                                  CHECK (status IN ('pending_triage','triaging','awaiting_approval',
                                                    'approved','rejected','dispatched','auto_resolved','triage_failed')),
            severity              VARCHAR(8) CHECK (
                                      severity IS NULL OR severity IN ('P0','P1','P2','P3')
                                  ),
            category              VARCHAR(64),
            root_cause_hypothesis TEXT,
            confidence            REAL CHECK (
                                      confidence IS NULL OR (confidence >= 0 AND confidence <= 1)
                                  ),
            proposed_action       VARCHAR(64),
            citations_json        JSONB NOT NULL DEFAULT '[]'::jsonb,
            recommended_steps     JSONB NOT NULL DEFAULT '[]'::jsonb,
            prompt_version        VARCHAR(64),
            model_name            VARCHAR(128),
            total_cost_usd        NUMERIC(10, 6) NOT NULL DEFAULT 0,
            approved_by           UUID REFERENCES users(id),
            approved_at           TIMESTAMPTZ,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_incidents_tenant_feed ON incidents (tenant_id, status, created_at DESC);

        CREATE TABLE runbooks (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            title           VARCHAR(300) NOT NULL,
            source_path     VARCHAR(512),
            content_hash    VARCHAR(64) NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, title)
        );

        CREATE TABLE runbook_chunks (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            runbook_id      UUID NOT NULL REFERENCES runbooks(id) ON DELETE CASCADE,
            chunk_index     INT NOT NULL,
            section_heading VARCHAR(300),
            content         TEXT NOT NULL,
            token_count     INT NOT NULL,
            embedding       vector(1536) NOT NULL,
            tsv             tsvector GENERATED ALWAYS AS (
                                to_tsvector(
                                    'english',
                                    coalesce(section_heading, '') || ' ' || content
                                )
                            ) STORED,
            UNIQUE (runbook_id, chunk_index)
        );
        CREATE INDEX idx_chunks_vec_hnsw ON runbook_chunks USING hnsw (embedding vector_cosine_ops);
        CREATE INDEX idx_chunks_tsv_gin ON runbook_chunks USING gin (tsv);

        CREATE TABLE dlq_items (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            webhook_id      UUID NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
            trace_id        UUID NOT NULL,
            error_type      VARCHAR(128) NOT NULL,
            error_message   TEXT NOT NULL,
            stack_trace     TEXT,
            attempts        INT NOT NULL,
            status          VARCHAR(32) NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open','replaying','resolved','discarded')),
            replay_count    INT NOT NULL DEFAULT 0,
            last_failed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at     TIMESTAMPTZ
        );
        CREATE INDEX idx_dlq_tenant_open ON dlq_items (tenant_id, status, last_failed_at DESC);

        CREATE TABLE trace_spans (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            trace_id          UUID NOT NULL,
            parent_span_id    UUID,
            span_name         VARCHAR(128) NOT NULL,
            status            VARCHAR(16) NOT NULL CHECK (status IN ('ok', 'error')),
            started_at        TIMESTAMPTZ NOT NULL,
            duration_ms       NUMERIC(10, 2) NOT NULL,
            prompt_tokens     INT NOT NULL DEFAULT 0,
            completion_tokens INT NOT NULL DEFAULT 0,
            cost_usd          NUMERIC(10, 6) NOT NULL DEFAULT 0,
            metadata_json     JSONB NOT NULL DEFAULT '{}'::jsonb
        );
        CREATE INDEX idx_trace_spans_lookup ON trace_spans (tenant_id, trace_id, started_at ASC);

        CREATE TABLE audit_logs (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            actor_user_id   UUID REFERENCES users(id),
            action          VARCHAR(128) NOT NULL,
            resource_type   VARCHAR(64) NOT NULL,
            resource_id     UUID,
            details_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE eval_runs (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            git_sha             VARCHAR(64) NOT NULL,
            prompt_version      VARCHAR(64) NOT NULL,
            model_name          VARCHAR(128) NOT NULL,
            dataset_version     VARCHAR(64) NOT NULL,
            total_cases         INT NOT NULL,
            severity_macro_f1   REAL NOT NULL,
            citation_valid_rate REAL NOT NULL,
            injection_pass_rate REAL NOT NULL,
            tool_accuracy       REAL NOT NULL,
            p95_latency_ms      REAL NOT NULL,
            cost_per_1k_usd     REAL NOT NULL,
            passed_gate         BOOLEAN NOT NULL,
            report_json         JSONB NOT NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        END
        $migration$;
        """
    )

    # Enable & FORCE PostgreSQL Row-Level Security on every tenant-scoped table.
    for table in TENANT_SCOPED_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        op.get_bind().exec_driver_sql(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {table}
                USING (
                    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                )
                WITH CHECK (
                    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                );
            """
        )

    # Least-privilege grants for runtime non-superuser role if it exists.
    op.get_bind().exec_driver_sql(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opsbridge_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON ALL TABLES IN SCHEMA public TO opsbridge_app;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO opsbridge_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for table in (
        "eval_runs",
        "audit_logs",
        "trace_spans",
        "dlq_items",
        "runbook_chunks",
        "runbooks",
        "incidents",
        "outbox_events",
        "webhooks",
        "integration_secrets",
        "users",
        "tenants",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")
