"""Dead-Letter Queue inspection and atomic RBAC-protected replay routes."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import desc, select, update

from app.auth import AuthContext, require_role
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import AuditLog, DLQItem, OutboxEvent, Webhook
from opsbridge_shared.schemas import JobEnvelope

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/dlq", tags=["dlq"])


class DLQItemRead(BaseModel):
    id: UUID
    webhook_id: UUID
    trace_id: UUID
    error_type: str
    error_message: str
    stack_trace: str | None
    attempts: int
    status: str
    replay_count: int
    last_failed_at: datetime


class ReplayResponse(BaseModel):
    status: str
    dlq_item_id: UUID
    new_trace_id: UUID
    parent_trace_id: UUID


class DiscardResponse(BaseModel):
    status: str
    dlq_item_id: UUID


@router.get("", response_model=list[DLQItemRead])
async def list_dlq_items(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
    status_filter: Annotated[str | None, Query(alias="status")] = "open",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DLQItemRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        stmt = (
            select(DLQItem).order_by(desc(DLQItem.last_failed_at)).offset(offset).limit(limit)
        )
        if status_filter and status_filter != "all":
            stmt = stmt.where(DLQItem.status == status_filter)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            DLQItemRead(
                id=row.id,
                webhook_id=row.webhook_id,
                trace_id=row.trace_id,
                error_type=row.error_type,
                error_message=row.error_message,
                stack_trace=row.stack_trace,
                attempts=row.attempts,
                status=row.status,
                replay_count=row.replay_count,
                last_failed_at=row.last_failed_at,
            )
            for row in rows
        ]


@router.post("/{dlq_item_id}/replay", response_model=ReplayResponse)
async def replay_dlq_item(
    dlq_item_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ReplayResponse:
    new_trace_id = uuid4()
    parent_trace_id: UUID | None = None
    envelope_json: str | None = None
    outbox_id: UUID | None = None

    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        # Atomic transition prevents concurrent double-replay when two engineers click at once.
        dlq_item = (
            await session.execute(
                update(DLQItem)
                .where(DLQItem.id == dlq_item_id, DLQItem.status == "open")
                .values(status="replaying", replay_count=DLQItem.replay_count + 1)
                .returning(DLQItem)
            )
        ).scalar_one_or_none()
        if dlq_item is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="DLQ item not found or not in 'open' state",
            )

        webhook = (
            await session.execute(select(Webhook).where(Webhook.id == dlq_item.webhook_id))
        ).scalar_one()
        parent_trace_id = dlq_item.trace_id

        envelope = JobEnvelope(
            webhook_id=webhook.id,
            tenant_id=ctx.tenant_id,
            provider=webhook.provider,  # type: ignore[arg-type]
            event_type=webhook.event_type,
            trace_id=new_trace_id,
            parent_trace_id=parent_trace_id,
            dlq_item_id=dlq_item.id,
            attempt=0,
            enqueued_at=datetime.now(UTC),
        )
        envelope_json = envelope.model_dump_json()

        outbox = OutboxEvent(
            tenant_id=ctx.tenant_id,
            webhook_id=webhook.id,
            trace_id=new_trace_id,
            stream_name=settings.stream_name,
            payload=envelope.model_dump(mode="json"),
            status="pending",
        )
        session.add(outbox)
        await session.flush()
        outbox_id = outbox.id

        await session.execute(
            update(Webhook)
            .where(Webhook.id == webhook.id)
            .values(status="queued", attempts=0, trace_id=new_trace_id)
        )
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="dlq.replay",
                resource_type="dlq_item",
                resource_id=dlq_item.id,
                details_json={
                    "webhook_id": str(webhook.id),
                    "parent_trace_id": str(parent_trace_id),
                    "new_trace_id": str(new_trace_id),
                },
            )
        )

    assert envelope_json is not None and outbox_id is not None and parent_trace_id is not None
    try:
        await request.app.state.redis.xadd(settings.stream_name, {"envelope": envelope_json})
        async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == outbox_id)
                .values(status="published", published_at=datetime.now(UTC))
            )
    except Exception as exc:
        logger.warning(
            "dlq_replay_fast_publish_failed_will_sweep",
            outbox_id=str(outbox_id),
            dlq_item_id=str(dlq_item_id),
            error=str(exc),
        )  # Outbox sweeper handles transient Redis failure safely.

    return ReplayResponse(
        status="replaying",
        dlq_item_id=dlq_item_id,
        new_trace_id=new_trace_id,
        parent_trace_id=parent_trace_id,
    )


@router.post("/{dlq_item_id}/discard", response_model=DiscardResponse)
async def discard_dlq_item(
    dlq_item_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
) -> DiscardResponse:
    now = datetime.now(UTC)
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        row = (
            await session.execute(
                update(DLQItem)
                .where(
                    DLQItem.id == dlq_item_id,
                    DLQItem.status.in_(("open", "replaying")),
                )
                .values(status="discarded", resolved_at=now)
                .returning(DLQItem)
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="DLQ item not found or already resolved/discarded",
            )
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="dlq.discard",
                resource_type="dlq_item",
                resource_id=row.id,
                details_json={"webhook_id": str(row.webhook_id)},
            )
        )
    return DiscardResponse(status="discarded", dlq_item_id=dlq_item_id)
