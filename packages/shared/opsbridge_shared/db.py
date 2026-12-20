"""SQLAlchemy 2.0 async engine, session management, and PostgreSQL RLS helpers."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from opsbridge_shared.config import Settings

TENANT_GUC_NAME = "app.current_tenant_id"


def normalize_asyncpg_url(url: str) -> str:
    """Normalize libpq-style URLs (e.g. Neon/Supabase sslmode) for SQLAlchemy + asyncpg."""
    normalized = url.strip()
    if normalized.startswith("postgres://"):
        normalized = "postgresql+asyncpg://" + normalized[len("postgres://") :]
    elif normalized.startswith("postgresql://"):
        normalized = "postgresql+asyncpg://" + normalized[len("postgresql://") :]

    parts = urlsplit(normalized)
    if not parts.query:
        return normalized

    raw_params = parse_qsl(parts.query, keep_blank_values=True)
    has_ssl = any(k.lower() == "ssl" for k, _ in raw_params)
    cleaned: list[tuple[str, str]] = []
    for key, value in raw_params:
        lower = key.lower()
        if lower == "channel_binding":
            # asyncpg rejects libpq's channel_binding parameter.
            continue
        if lower == "sslmode":
            if not has_ssl and value.lower() in ("require", "verify-ca", "verify-full"):
                cleaned.append(("ssl", "require"))
                has_ssl = True
            elif not has_ssl and value.lower() == "disable":
                cleaned.append(("ssl", "disable"))
                has_ssl = True
            continue
        cleaned.append((key, value))

    return urlunsplit(parts._replace(query=urlencode(cleaned)))


def create_engine(settings: Settings, *, admin: bool = False) -> AsyncEngine:
    raw_url = settings.database_admin_url if admin else settings.database_url
    url = normalize_asyncpg_url(raw_url)
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def set_tenant_context(session: AsyncSession, tenant_id: UUID) -> None:
    """Bind tenant_id strictly to the current PostgreSQL transaction via set_config.

    Using is_local=true guarantees pooled connections never leak tenant state
    across requests or background jobs.
    """
    await session.execute(
        text("SELECT set_config(:guc, :tid, true)"),
        {"guc": TENANT_GUC_NAME, "tid": str(tenant_id)},
    )


@asynccontextmanager
async def tenant_session(
    session_factory: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
) -> AsyncIterator[AsyncSession]:
    """Open a DB transaction scoped to a single tenant via PostgreSQL RLS."""
    async with session_factory() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        yield session
