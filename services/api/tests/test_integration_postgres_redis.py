"""Integration tests requiring running PostgreSQL (pgvector) + Redis.

Run with:
    uv run pytest -m integration -v
"""

import asyncio
import hashlib
import hmac
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import func, select

from app.main import create_app
from opsbridge_shared.config import get_settings
from opsbridge_shared.crypto import decrypt_secret
from opsbridge_shared.db import create_engine, create_session_factory, tenant_session
from opsbridge_shared.models import Incident, IntegrationSecret, Tenant, Webhook


@pytest.mark.integration
async def test_rls_blocks_cross_tenant_reads() -> None:
    settings = get_settings()
    engine = create_engine(settings, admin=False)
    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            tenants = (await session.execute(select(Tenant).limit(2))).scalars().all()
        assert len(tenants) >= 2, "Run `make seed` before integration tests"
        tenant_a, tenant_b = tenants[0], tenants[1]

        webhook_id = uuid.uuid4()
        async with tenant_session(session_factory, tenant_a.id) as session:
            session.add(
                Webhook(
                    id=webhook_id,
                    tenant_id=tenant_a.id,
                    provider="github",
                    external_delivery_id=f"rls-test-{webhook_id}",
                    event_type="issues",
                    signature_valid=True,
                    raw_headers={},
                    raw_payload={"test": True},
                    trace_id=uuid.uuid4(),
                    status="received",
                )
            )

        # Tenant B MUST see zero rows for Tenant A's webhook.
        async with tenant_session(session_factory, tenant_b.id) as session:
            leaked = (
                await session.execute(select(Webhook).where(Webhook.id == webhook_id))
            ).scalar_one_or_none()
            assert leaked is None
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_concurrent_duplicate_webhooks_create_single_row() -> None:
    settings = get_settings()
    app = create_app()
    engine = create_engine(settings, admin=False)
    session_factory = create_session_factory(engine)
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis_client

    try:
        async with session_factory() as session:
            tenant = (
                await session.execute(select(Tenant).where(Tenant.slug == "acme-prod"))
            ).scalar_one()
        async with tenant_session(session_factory, tenant.id) as session:
            secret_row = (
                await session.execute(
                    select(IntegrationSecret)
                    .where(
                        IntegrationSecret.provider == "github",
                        IntegrationSecret.active.is_(True),
                    )
                    .order_by(IntegrationSecret.key_version.desc())
                    .limit(1)
                )
            ).scalar_one()
        secret = decrypt_secret(secret_row.secret_enc, settings.secret_encryption_key)

        raw = b'{"action":"opened","issue":{"title":"Concurrency test"}}'
        sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        delivery_id = f"dup-{uuid.uuid4()}"
        headers = {
            "X-Hub-Signature-256": sig,
            "X-GitHub-Delivery": delivery_id,
            "X-GitHub-Event": "issues",
            "Content-Type": "application/json",
        }

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                *[
                    client.post("/webhooks/github/acme-prod", content=raw, headers=headers)
                    for _ in range(20)
                ]
            )

        codes = [r.status_code for r in responses]
        assert codes.count(202) == 1
        assert codes.count(200) == 19

        async with tenant_session(session_factory, tenant.id) as session:
            wh_count = (
                await session.execute(
                    select(func.count(Webhook.id)).where(
                        Webhook.external_delivery_id == delivery_id
                    )
                )
            ).scalar_one()
            assert wh_count == 1
            inc_count = (
                await session.execute(
                    select(func.count(Incident.id))
                    .join(Webhook, Incident.webhook_id == Webhook.id)
                    .where(Webhook.external_delivery_id == delivery_id)
                )
            ).scalar_one()
            assert inc_count <= 1
    finally:
        await redis_client.aclose()
        await engine.dispose()
