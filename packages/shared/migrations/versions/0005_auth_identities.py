"""Add auth_identities directory table mapping Neon Auth / email to tenant & user.

Revision ID: 0005_auth_identities
Revises: 0004_fix_secret_constraints
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_auth_identities"
down_revision: str | None = "0004_fix_secret_constraints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    statements = (
        """
        CREATE TABLE IF NOT EXISTS auth_identities (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            neon_auth_sub VARCHAR(128) UNIQUE,
            email         VARCHAR(320) NOT NULL UNIQUE,
            tenant_id     UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            user_id       UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        INSERT INTO auth_identities (email, tenant_id, user_id)
        SELECT lower(email), tenant_id, id
        FROM users
        ON CONFLICT (email) DO NOTHING
        """,
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opsbridge_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON TABLE auth_identities TO opsbridge_app;
            END IF;
        END
        $$
        """,
    )
    for sql in statements:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS auth_identities CASCADE")
