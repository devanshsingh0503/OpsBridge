"""Idempotent Dead-Letter Queue persistence and Redis DLQ stream publishing."""

import traceback
from datetime import UTC, datetime
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.metrics import WORKER_DLQ_ROUTED_TOTAL
from opsbridge_shared.config import Settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import DLQItem, Incident, TraceSpan, Webhook
from opsbridge_shared.schemas import JobEnvelope

logger = get_logger(__name__)


async def send_to_dlq(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    envelope: JobEnvelope,
    exc: BaseException,
    attempts: int,
) -> None:
    """Persist exhausted or poison job idempotently to dlq_items and publish to DLQ stream."""
    error_type = type(exc).__name__
    error_message = str(exc)[:2000]
    stack_trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:8000]
    now = datetime.now(UTC)

    async with tenant_session(session_factory, envelope.tenant_id) as session:
        existing_dlq: DLQItem | None = None
        if envelope.dlq_item_id is not None:
            existing_dlq = (
                await session.execute(
                    select(DLQItem)
                    .where(DLQItem.id == envelope.dlq_item_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
        if existing_dlq is None:
            existing_dlq = (
                await session.execute(
                    select(DLQItem)
                    .where(
                        DLQItem.webhook_id == envelope.webhook_id,
                        DLQItem.status.in_(("open", "replaying")),
                    )
                    .order_by(DLQItem.last_failed_at.desc())
                    .limit(1)
                    .with_for_update()
                )
            ).scalar_one_or_none()

        if existing_dlq is not None:
            existing_dlq.trace_id = envelope.trace_id
            existing_dlq.error_type = error_type
            existing_dlq.error_message = error_message
            existing_dlq.stack_trace = stack_trace
            existing_dlq.attempts = attempts
            existing_dlq.status = "open"
            existing_dlq.last_failed_at = now
            existing_dlq.resolved_at = None
        else:
            session.add(
                DLQItem(
                    tenant_id=envelope.tenant_id,
                    webhook_id=envelope.webhook_id,
                    trace_id=envelope.trace_id,
                    error_type=error_type,
                    error_message=error_message,
                    stack_trace=stack_trace,
                    attempts=attempts,
                    status="open",
                    last_failed_at=now,
                )
            )

        await session.execute(
            update(Webhook)
            .where(Webhook.id == envelope.webhook_id)
            .values(status="dlq", attempts=attempts)
        )
        await session.execute(
            update(Incident)
            .where(
                Incident.webhook_id == envelope.webhook_id,
                Incident.status.in_(("pending_triage", "triaging")),
            )
            .values(
                status="triage_failed",
                severity=func.coalesce(Incident.severity, "P2"),
                root_cause_hypothesis=func.coalesce(
                    Incident.root_cause_hypothesis,
                    "Automated triage failed after retries and was routed to DLQ for replay.",
                ),
                updated_at=now,
            )
        )
        session.add(
            TraceSpan(
                tenant_id=envelope.tenant_id,
                trace_id=envelope.trace_id,
                span_name="worker.dlq_routed",
                status="error",
                started_at=now,
                duration_ms=Decimal("0.01"),
                metadata_json={"error_type": error_type, "attempts": attempts},
            )
        )

    try:
        await redis_client.xadd(
            settings.dlq_stream_name,
            {
                "webhook_id": str(envelope.webhook_id),
                "tenant_id": str(envelope.tenant_id),
                "trace_id": str(envelope.trace_id),
                "error_type": error_type,
                "error_message": error_message,
            },
        )
    except Exception as redis_exc:
        logger.warning(
            "dlq_redis_stream_publish_failed",
            webhook_id=str(envelope.webhook_id),
            trace_id=str(envelope.trace_id),
            error=str(redis_exc),
        )

    WORKER_DLQ_ROUTED_TOTAL.labels(provider=envelope.provider, error_type=error_type).inc()
    logger.error(
        "job_routed_to_dlq",
        webhook_id=str(envelope.webhook_id),
        tenant_id=str(envelope.tenant_id),
        trace_id=str(envelope.trace_id),
        error_type=error_type,
        attempts=attempts,
    )
