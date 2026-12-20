"""Drop stale 0001 constraints on integration_secrets that blocked rotation and new providers.

Revision ID: 0004_fix_secret_constraints
Revises: 0003_deployments_and_credentials
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_fix_secret_constraints"
down_revision: str | None = "0003_deployments_and_credentials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    statements = (
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS integration_secrets_tenant_id_provider_key
        """,
        """
        ALTER TABLE integration_secrets
            DROP CONSTRAINT IF EXISTS integration_secrets_provider_check
        """,
    )
    for sql in statements:
        op.execute(sql)


def downgrade() -> None:
    statements = (
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'integration_secrets_provider_check'
            ) THEN
                ALTER TABLE integration_secrets
                    ADD CONSTRAINT integration_secrets_provider_check
                    CHECK (provider IN ('github', 'stripe', 'slack'));
            END IF;
        END
        $$
        """,
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'integration_secrets_tenant_id_provider_key'
            ) THEN
                ALTER TABLE integration_secrets
                    ADD CONSTRAINT integration_secrets_tenant_id_provider_key
                    UNIQUE (tenant_id, provider);
            END IF;
        END
        $$
        """,
    )
    for sql in statements:
        op.execute(sql)
