"""Security & hardening schema: dual-key secret rotation, user revocation, audit index.

Revision ID: 0002_security_and_hardening
Revises: 0001_initial_schema
Create Date: 2026-12-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_security_and_hardening"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    statements = (
        """
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true,
            ADD COLUMN IF NOT EXISTS token_version INT NOT NULL DEFAULT 1,
            ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ
        """,
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS uq_integration_secrets_tenant_provider
        """,
        """
        ALTER TABLE integration_secrets
            ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ
        """,
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'uq_integration_secrets_tenant_provider_ver'
            ) THEN
                ALTER TABLE integration_secrets
                    ADD CONSTRAINT uq_integration_secrets_tenant_provider_ver
                    UNIQUE (tenant_id, provider, key_version);
            END IF;
        END
        $$
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_integration_secrets_active
            ON integration_secrets (tenant_id, provider, active, key_version DESC)
        """,
        """
        ALTER TABLE runbooks
            ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(128)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant_created
            ON audit_logs (tenant_id, created_at DESC)
        """,
    )
    for sql in statements:
        op.execute(sql)


def downgrade() -> None:
    statements = (
        "DROP INDEX IF EXISTS idx_audit_logs_tenant_created",
        "ALTER TABLE runbooks DROP COLUMN IF EXISTS embedding_model",
        "DROP INDEX IF EXISTS idx_integration_secrets_active",
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS uq_integration_secrets_tenant_provider_ver
        """,
        "ALTER TABLE integration_secrets DROP COLUMN IF EXISTS expires_at",
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'uq_integration_secrets_tenant_provider'
            ) THEN
                ALTER TABLE integration_secrets
                    ADD CONSTRAINT uq_integration_secrets_tenant_provider
                    UNIQUE (tenant_id, provider);
            END IF;
        END
        $$
        """,
        """
        ALTER TABLE users
            DROP COLUMN IF EXISTS last_login_at,
            DROP COLUMN IF EXISTS token_version,
            DROP COLUMN IF EXISTS is_active
        """,
    )
    for sql in statements:
        op.execute(sql)
