"""Idempotent PostgreSQL bootstrapper for managed cloud DBs (Neon, Supabase, RDS).

Ensures `pgcrypto` and `vector` extensions exist, provisions the non-superuser
runtime role (`DATABASE_URL` user) with `NOBYPASSRLS`, and grants schema/table privileges
so PostgreSQL `FORCE ROW LEVEL SECURITY` enforces strict tenant isolation.
"""

import asyncio
import re

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from opsbridge_shared.config import get_settings
from opsbridge_shared.db import normalize_asyncpg_url

_SAFE_PG_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def parse_runtime_role_and_db(database_url: str, admin_url: str) -> tuple[str, str, str]:
    """Validate and extract (runtime_user, runtime_password, db_name) from URLs."""
    app_parsed = make_url(normalize_asyncpg_url(database_url))
    admin_parsed = make_url(normalize_asyncpg_url(admin_url))
    app_user = (app_parsed.username or "").strip()
    app_password = app_parsed.password or ""
    db_name = (app_parsed.database or admin_parsed.database or "").strip()

    if not _SAFE_PG_IDENT.match(app_user):
        raise ValueError(f"Unsafe or missing runtime PostgreSQL role name: {app_user!r}")
    if not _SAFE_PG_IDENT.match(db_name):
        raise ValueError(f"Unsafe or missing PostgreSQL database name: {db_name!r}")
    return app_user, app_password, db_name


def _pg_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


async def bootstrap_database() -> None:
    """Create extensions, runtime RLS role, and schema/table grants idempotently."""
    settings = get_settings()
    admin_url = normalize_asyncpg_url(settings.database_admin_url)
    admin_parsed = make_url(admin_url)
    app_user, app_password, db_name = parse_runtime_role_and_db(
        settings.database_url, settings.database_admin_url
    )

    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

            if app_user != (admin_parsed.username or ""):
                exists = (
                    await conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :role"),
                        {"role": app_user},
                    )
                ).scalar_one_or_none()

                if exists is None:
                    if not app_password:
                        raise RuntimeError(
                            f"Role {app_user!r} does not exist and DATABASE_URL has no password"
                        )
                    await conn.execute(
                        text(
                            f"CREATE ROLE {app_user} WITH LOGIN "
                            f"PASSWORD {_pg_literal(app_password)} "
                            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                        )
                    )
                    print(f"[BOOTSTRAP] Created non-superuser role '{app_user}'")
                elif app_password:
                    await conn.execute(
                        text(f"ALTER ROLE {app_user} WITH PASSWORD {_pg_literal(app_password)}")
                    )

                await conn.execute(text(f"GRANT CONNECT ON DATABASE {db_name} TO {app_user}"))
                await conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {app_user}"))
                await conn.execute(
                    text(
                        f"GRANT SELECT, INSERT, UPDATE, DELETE "
                        f"ON ALL TABLES IN SCHEMA public TO {app_user}"
                    )
                )
                await conn.execute(
                    text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app_user}")
                )
                await conn.execute(
                    text(
                        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {app_user}"
                    )
                )
                await conn.execute(
                    text(
                        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                        f"GRANT USAGE, SELECT ON SEQUENCES TO {app_user}"
                    )
                )
                print(f"[BOOTSTRAP] Verified privileges for role '{app_user}' on '{db_name}'")
            else:
                print(
                    "[BOOTSTRAP] Runtime role matches admin role; skipping separate role creation"
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(bootstrap_database())
