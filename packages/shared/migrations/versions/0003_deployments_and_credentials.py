"""Add tenant-scoped deployments table, outbound credential types, and retention index.

Revision ID: 0003_deployments_and_credentials
Revises: 0002_security_and_hardening
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003_deployments_and_credentials"
down_revision: str | None = "0002_security_and_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    statements = (
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS ck_secret_provider
        """,
        """
        ALTER TABLE integration_secrets
            ADD CONSTRAINT ck_secret_provider
            CHECK (provider IN ('github', 'stripe', 'slack', 'github_api', 'pagerduty'))
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_trace_spans_started_at
            ON trace_spans (tenant_id, started_at DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS deployments (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            service       VARCHAR(128) NOT NULL,
            environment   VARCHAR(64) NOT NULL DEFAULT 'production',
            commit_sha    VARCHAR(64) NOT NULL,
            status        VARCHAR(32) NOT NULL
                          CHECK (status IN ('started', 'succeeded', 'failed', 'rolled_back')),
            actor         VARCHAR(128),
            metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            deployed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_deployments_tenant_service_time
            ON deployments (tenant_id, service, deployed_at DESC)
        """,
        "ALTER TABLE deployments ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE deployments FORCE ROW LEVEL SECURITY",
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                WHERE tablename = 'deployments' AND policyname = 'deployments_tenant_isolation'
            ) THEN
                CREATE POLICY deployments_tenant_isolation ON deployments
                    USING (
                        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                    )
                    WITH CHECK (
                        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                    );
            END IF;
        END
        $$
        """,
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opsbridge_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON TABLE deployments TO opsbridge_app;
            END IF;
        END
        $$
        """,
    )
    for sql in statements:
        op.execute(sql)


def downgrade() -> None:
    statements = (
        "DROP TABLE IF EXISTS deployments CASCADE",
        "DROP INDEX IF EXISTS idx_trace_spans_started_at",
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS ck_secret_provider
        """,
        """
        ALTER TABLE integration_secrets
            ADD CONSTRAINT ck_secret_provider
            CHECK (provider IN ('github', 'stripe', 'slack'))
        """,
    )
    for sql in statements:
        op.execute(sql)
