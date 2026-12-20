"""End-to-end integration tests for worker job handling, Hybrid RAG, and DLQ replay."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select

from app.handlers.triage_handler import handle_job
from app.reliability.dlq import send_to_dlq
from app.reliability.retry import RetryableJobError
from opsbridge_shared.config import get_settings
from opsbridge_shared.db import create_engine, create_session_factory, tenant_session
from opsbridge_shared.models import Deployment, DLQItem, Incident, Tenant, TraceSpan, Webhook
from opsbridge_shared.schemas import JobEnvelope


@pytest.mark.integration
async def test_worker_handle_job_and_dlq_replay_e2e() -> None:
    settings = get_settings()
    engine = create_engine(settings, admin=False)
    session_factory = create_session_factory(engine)
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)

    try:
        async with session_factory() as session:
            tenant = (
                await session.execute(select(Tenant).where(Tenant.slug == "acme-prod"))
            ).scalar_one()

        webhook_id = uuid4()
        trace_id = uuid4()
        async with tenant_session(session_factory, tenant.id) as session:
            session.add(
                Deployment(
                    tenant_id=tenant.id,
                    service="api",
                    environment="production",
                    commit_sha="a1b2c3d4",
                    status="succeeded",
                    actor="ci-bot",
                )
            )
            session.add(
                Webhook(
                    id=webhook_id,
                    tenant_id=tenant.id,
                    provider="github",
                    external_delivery_id=f"worker-e2e-{webhook_id}",
                    event_type="issues",
                    signature_valid=True,
                    raw_headers={},
                    raw_payload={"issue": {"title": "FATAL 53300 remaining connection slots"}},
                    trace_id=trace_id,
                    status="queued",
                )
            )

        env = JobEnvelope(
            webhook_id=webhook_id,
            tenant_id=tenant.id,
            provider="github",
            event_type="issues",
            trace_id=trace_id,
            attempt=0,
            enqueued_at=datetime.now(UTC),
        )

        # Simulate initial DLQ failure then idempotent replay recovery.
        await send_to_dlq(
            session_factory=session_factory,
            redis_client=redis_client,
            settings=settings,
            envelope=env,
            exc=RetryableJobError("simulated outage"),
            attempts=5,
        )

        async with tenant_session(session_factory, tenant.id) as session:
            dlq_row = (
                await session.execute(select(DLQItem).where(DLQItem.webhook_id == webhook_id))
            ).scalar_one()
            dlq_id = dlq_row.id

        replay_trace = uuid4()
        replay_env = JobEnvelope(
            webhook_id=webhook_id,
            tenant_id=tenant.id,
            provider="github",
            event_type="issues",
            trace_id=replay_trace,
            parent_trace_id=trace_id,
            dlq_item_id=dlq_id,
            attempt=0,
            enqueued_at=datetime.now(UTC),
        )

        outcome = await handle_job(session_factory=session_factory, envelope=replay_env)
        assert outcome == "processed"

        async with tenant_session(session_factory, tenant.id) as session:
            inc = (
                await session.execute(select(Incident).where(Incident.webhook_id == webhook_id))
            ).scalar_one()
            assert inc.status == "awaiting_approval"
            assert inc.trace_id == replay_trace

            dlq_after = (
                await session.execute(select(DLQItem).where(DLQItem.id == dlq_id))
            ).scalar_one()
            assert dlq_after.status == "resolved"

            span_count = (
                await session.execute(
                    select(func.count(TraceSpan.id)).where(TraceSpan.trace_id == replay_trace)
                )
            ).scalar_one()
            assert span_count >= 2
    finally:
        await redis_client.aclose()
        await engine.dispose()
