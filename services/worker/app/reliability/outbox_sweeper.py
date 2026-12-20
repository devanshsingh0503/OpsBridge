"""RLS-safe transactional outbox sweeper guaranteeing zero lost webhooks."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.metrics import WORKER_OUTBOX_SWEPT_TOTAL
from opsbridge_shared.config import Settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import OutboxEvent, Tenant, Webhook

logger = get_logger(__name__)


async def sweep_pending_outbox(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    batch_per_tenant: int = 50,
) -> int:
    """Publish stale pending outbox rows safely per tenant without holding locks over failures."""
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.outbox_stale_seconds)
    published_total = 0

    async with session_factory() as session:
        tenant_ids = (await session.execute(select(Tenant.id))).scalars().all()

    for tenant_id in tenant_ids:
        claimed_rows: list[tuple[UUID, UUID, str, str]] = []
        async with tenant_session(session_factory, tenant_id) as session:
            rows = (
                await session.execute(
                    select(OutboxEvent)
                    .where(
                        OutboxEvent.status == "pending",
                        OutboxEvent.created_at <= cutoff,
                    )
                    .order_by(OutboxEvent.created_at.asc())
                    .limit(batch_per_tenant)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            if not rows:
                continue

            for event in rows:
                claimed_rows.append(
                    (event.id, event.webhook_id, event.stream_name, json.dumps(event.payload))
                )

            published_event_ids: list[UUID] = []
            published_webhook_ids: list[UUID] = []
            for event_id, webhook_id, stream_name, payload_json in claimed_rows:
                try:
                    await redis_client.xadd(stream_name, {"envelope": payload_json})
                    published_event_ids.append(event_id)
                    published_webhook_ids.append(webhook_id)
                except Exception as exc:
                    logger.warning(
                        "outbox_sweep_xadd_failed",
                        tenant_id=str(tenant_id),
                        outbox_id=str(event_id),
                        error=str(exc),
                    )
                    break

            if published_event_ids:
                now = datetime.now(UTC)
                await session.execute(
                    update(OutboxEvent)
                    .where(OutboxEvent.id.in_(published_event_ids))
                    .values(status="published", published_at=now)
                )
                await session.execute(
                    update(Webhook)
                    .where(Webhook.id.in_(published_webhook_ids), Webhook.status == "received")
                    .values(status="queued")
                )
                published_total += len(published_event_ids)

    if published_total > 0:
        WORKER_OUTBOX_SWEPT_TOTAL.inc(published_total)
        logger.info("outbox_sweep_published", count=published_total)
    return published_total
