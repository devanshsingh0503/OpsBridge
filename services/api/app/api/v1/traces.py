"""Trace waterfall endpoint powering the Ops Console latency & cost inspector."""

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import asc, select

from app.auth import AuthContext, require_role
from opsbridge_shared.db import tenant_session
from opsbridge_shared.models import TraceSpan
from opsbridge_shared.schemas import TraceSpanRead, TraceWaterfallResponse

router = APIRouter(prefix="/api/v1/traces", tags=["traces"])


@router.get("/{trace_id}", response_model=TraceWaterfallResponse)
async def get_trace_waterfall(
    trace_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
) -> TraceWaterfallResponse:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        rows = (
            await session.execute(
                select(TraceSpan)
                .where(TraceSpan.trace_id == trace_id)
                .order_by(asc(TraceSpan.started_at))
            )
        ).scalars().all()
        if not rows:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trace not found",
            )

        spans = [
            TraceSpanRead(
                id=row.id,
                trace_id=row.trace_id,
                parent_span_id=row.parent_span_id,
                span_name=row.span_name,
                status=row.status,  # type: ignore[arg-type]
                started_at=row.started_at,
                duration_ms=row.duration_ms,
                prompt_tokens=row.prompt_tokens,
                completion_tokens=row.completion_tokens,
                cost_usd=row.cost_usd,
                metadata_json=row.metadata_json,
            )
            for row in rows
        ]
        return TraceWaterfallResponse(
            trace_id=trace_id,
            total_duration_ms=sum((s.duration_ms for s in spans), Decimal("0")),
            total_prompt_tokens=sum(s.prompt_tokens for s in spans),
            total_completion_tokens=sum(s.completion_tokens for s in spans),
            total_cost_usd=sum((s.cost_usd for s in spans), Decimal("0")),
            spans=spans,
        )
