"""RLS-safe periodic data retention & table pruning for OpsBridge operational tables."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from opsbridge_shared.config import Settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import AuditLog, DLQItem, Incident, Tenant, TraceSpan, Webhook

logger = get_logger(__name__)

_PRUNABLE_INCIDENT_STATUSES = ("dispatched", "auto_resolved", "rejected")


async def prune_expired_records(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    batch_per_tenant: int = 1000,
) -> dict[str, int]:
    """Delete aged operational rows per tenant inside bounded RLS transactions."""
    now = datetime.now(UTC)
    span_cutoff = now - timedelta(days=settings.retention_trace_span_days)
    dlq_cutoff = now - timedelta(days=settings.retention_dlq_resolved_days)
    webhook_cutoff = now - timedelta(days=settings.retention_webhook_days)
    audit_cutoff = now - timedelta(days=settings.retention_audit_log_days)

    totals = {"trace_spans": 0, "dlq_items": 0, "incidents": 0, "webhooks": 0, "audit_logs": 0}

    async with session_factory() as session:
        tenant_ids = (await session.execute(select(Tenant.id))).scalars().all()

    for tenant_id in tenant_ids:
        async with tenant_session(session_factory, tenant_id) as session:
            span_ids = (
                select(TraceSpan.id)
                .where(TraceSpan.started_at < span_cutoff)
                .limit(batch_per_tenant)
            )
            res = await session.execute(delete(TraceSpan).where(TraceSpan.id.in_(span_ids)))
            totals["trace_spans"] += int(res.rowcount or 0)  # type: ignore[attr-defined]

            dlq_ids = (
                select(DLQItem.id)
                .where(
                    DLQItem.status.in_(("resolved", "discarded")),
                    DLQItem.resolved_at.is_not(None),
                    DLQItem.resolved_at < dlq_cutoff,
                )
                .limit(batch_per_tenant)
            )
            res = await session.execute(delete(DLQItem).where(DLQItem.id.in_(dlq_ids)))
            totals["dlq_items"] += int(res.rowcount or 0)  # type: ignore[attr-defined]

            inc_ids = (
                select(Incident.id)
                .where(
                    Incident.status.in_(_PRUNABLE_INCIDENT_STATUSES),
                    Incident.created_at < webhook_cutoff,
                )
                .limit(batch_per_tenant)
            )
            res = await session.execute(delete(Incident).where(Incident.id.in_(inc_ids)))
            totals["incidents"] += int(res.rowcount or 0)  # type: ignore[attr-defined]

            wh_ids = (
                select(Webhook.id)
                .where(
                    Webhook.status == "processed",
                    Webhook.received_at < webhook_cutoff,
                    ~Webhook.id.in_(select(Incident.webhook_id)),
                )
                .limit(batch_per_tenant)
            )
            res = await session.execute(delete(Webhook).where(Webhook.id.in_(wh_ids)))
            totals["webhooks"] += int(res.rowcount or 0)  # type: ignore[attr-defined]

            audit_ids = (
                select(AuditLog.id)
                .where(AuditLog.created_at < audit_cutoff)
                .limit(batch_per_tenant)
            )
            res = await session.execute(delete(AuditLog).where(AuditLog.id.in_(audit_ids)))
            totals["audit_logs"] += int(res.rowcount or 0)  # type: ignore[attr-defined]

    if sum(totals.values()) > 0:
        logger.info("retention_prune_completed", **totals)
    return totals
