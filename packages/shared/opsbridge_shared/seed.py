"""Idempotent dev seed script creating demo tenants, encrypted secrets, and RBAC users."""

import asyncio
import secrets

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from opsbridge_shared.config import get_settings
from opsbridge_shared.crypto import encrypt_secret, mask_secret
from opsbridge_shared.db import create_engine, create_session_factory, set_tenant_context
from opsbridge_shared.models import AuthIdentity, IntegrationSecret, Tenant, User

ph = PasswordHasher()

DEMO_TENANTS = (
    ("acme-prod", "Acme Corp (Production)", "enterprise", 240),
    ("beta-staging", "Beta Labs (Staging)", "pro", 120),
)


async def seed() -> None:
    settings = get_settings()
    engine = create_engine(settings, admin=True)
    session_factory = create_session_factory(engine)

    async with session_factory() as session, session.begin():
        for slug, name, plan, rpm in DEMO_TENANTS:
            stmt = (
                pg_insert(Tenant)
                .values(slug=slug, name=name, plan=plan, rate_limit_rpm=rpm)
                .on_conflict_do_nothing(index_elements=["slug"])
            )
            await session.execute(stmt)
            tenant = (
                await session.execute(select(Tenant).where(Tenant.slug == slug))
            ).scalar_one()

            await set_tenant_context(session, tenant.id)

            # Seed RBAC users idempotently.
            users = (
                (f"admin@{slug}.example", settings.seed_default_admin_password, "admin"),
                (f"engineer@{slug}.example", settings.seed_default_engineer_password, "engineer"),
                (f"viewer@{slug}.example", settings.seed_default_viewer_password, "viewer"),
            )
            for email, raw_pw, role in users:
                user_stmt = (
                    pg_insert(User)
                    .values(
                        tenant_id=tenant.id,
                        email=email,
                        password_hash=ph.hash(raw_pw),
                        role=role,
                    )
                    .on_conflict_do_nothing(index_elements=["tenant_id", "email"])
                )
                await session.execute(user_stmt)
                seeded_user = (
                    await session.execute(select(User).where(User.email == email))
                ).scalar_one()
                await session.execute(
                    pg_insert(AuthIdentity)
                    .values(
                        email=email.lower(),
                        tenant_id=tenant.id,
                        user_id=seeded_user.id,
                    )
                    .on_conflict_do_nothing(index_elements=["email"])
                )

            # Seed encrypted webhook signing secrets idempotently.
            for provider in ("github", "stripe", "slack"):
                existing = (
                    await session.execute(
                        select(IntegrationSecret).where(
                            IntegrationSecret.tenant_id == tenant.id,
                            IntegrationSecret.provider == provider,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    continue

                raw_secret = f"whsec_{secrets.token_hex(16)}"
                session.add(
                    IntegrationSecret(
                        tenant_id=tenant.id,
                        provider=provider,
                        secret_enc=encrypt_secret(raw_secret, settings.secret_encryption_key),
                        secret_hint=mask_secret(raw_secret),
                    )
                )
                print(f"[SEED] {slug} / {provider} webhook secret: {raw_secret}")

    await engine.dispose()
    print("[SEED] Completed successfully.")


if __name__ == "__main__":
    asyncio.run(seed())
