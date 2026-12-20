"""Tenant-scoped incident feed, detail, and atomic human-in-the-loop approval routes."""

import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import desc, select, update

from app.auth import AuthContext, require_role
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.crypto import decrypt_secret
from opsbridge_shared.db import tenant_session
from opsbridge_shared.dispatcher import DispatchOutcome, dispatch_incident_action
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import (
    AuditLog,
    Incident,
    IntegrationSecret,
    Tenant,
    TraceSpan,
    Webhook,
)
from opsbridge_shared.network import is_safe_outbound_https_url
from opsbridge_shared.telemetry import export_otlp_spans

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


class IncidentRead(BaseModel):
    id: UUID
    webhook_id: UUID
    trace_id: UUID
    title: str
    status: str
    severity: str | None
    category: str | None
    root_cause_hypothesis: str | None
    confidence: float | None
    proposed_action: str | None
    citations_json: list[dict[str, Any]]
    recommended_steps: list[str]
    prompt_version: str | None
    model_name: str | None
    total_cost_usd: Decimal
    created_at: datetime
    updated_at: datetime


class ApprovalResponse(BaseModel):
    id: UUID
    status: str
    action: str
    mode: str
    channel: str = "dry_run"
    approved_by: UUID


def _to_read(row: Incident) -> IncidentRead:
    return IncidentRead(
        id=row.id,
        webhook_id=row.webhook_id,
        trace_id=row.trace_id,
        title=row.title,
        status=row.status,
        severity=row.severity,
        category=row.category,
        root_cause_hypothesis=row.root_cause_hypothesis,
        confidence=row.confidence,
        proposed_action=row.proposed_action,
        citations_json=row.citations_json,
        recommended_steps=row.recommended_steps,
        prompt_version=row.prompt_version,
        model_name=row.model_name,
        total_cost_usd=row.total_cost_usd,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("", response_model=list[IncidentRead])
async def list_incidents(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[IncidentRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        stmt = select(Incident).order_by(desc(Incident.created_at)).offset(offset).limit(limit)
        if status_filter:
            stmt = stmt.where(Incident.status == status_filter)
        rows = (await session.execute(stmt)).scalars().all()
        return [_to_read(row) for row in rows]


@router.get("/{incident_id}", response_model=IncidentRead)
async def get_incident(
    incident_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
) -> IncidentRead:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        row = (
            await session.execute(select(Incident).where(Incident.id == incident_id))
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found"
            )
        return _to_read(row)


@router.post("/{incident_id}/approve", response_model=ApprovalResponse)
async def approve_incident(
    incident_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApprovalResponse:
    """Atomically approve and dispatch an incident action with split DB transactions.

    Tx 1 claims awaiting_approval -> approved + audit log, releasing row locks BEFORE any
    outbound HTTP call; Tx 2 transitions approved -> dispatched (or logs dispatch failure).
    """
    now = datetime.now(UTC)
    slack_webhook_url: str | None = None
    oncall_webhook_url: str | None = None
    github_repo: str | None = None
    pagerduty_routing_key: str | None = None
    github_token: str | None = None

    async with request.app.state.session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))
        ).scalar_one_or_none()
        if tenant and isinstance(tenant.config_json, dict):
            raw_slack = tenant.config_json.get("slack_webhook_url")
            if isinstance(raw_slack, str) and is_safe_outbound_https_url(raw_slack):
                slack_webhook_url = raw_slack
            raw_oncall = tenant.config_json.get("oncall_webhook_url")
            if isinstance(raw_oncall, str) and is_safe_outbound_https_url(raw_oncall):
                oncall_webhook_url = raw_oncall
            if isinstance(tenant.config_json.get("github_repo"), str):
                github_repo = tenant.config_json["github_repo"]

    # Tx 1: Atomically transition awaiting_approval -> approved and load creds before HTTP call.
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        row = (
            await session.execute(
                update(Incident)
                .where(Incident.id == incident_id, Incident.status == "awaiting_approval")
                .values(
                    status="approved",
                    approved_by=ctx.user_id,
                    approved_at=now,
                    updated_at=now,
                )
                .returning(Incident)
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Incident not found or not awaiting approval",
            )

        webhook_row = (
            await session.execute(select(Webhook).where(Webhook.id == row.webhook_id))
        ).scalar_one_or_none()
        raw_payload = dict(webhook_row.raw_payload) if webhook_row else {}

        cred_rows = (
            await session.execute(
                select(IntegrationSecret)
                .where(
                    IntegrationSecret.provider.in_(("github_api", "pagerduty")),
                    IntegrationSecret.active.is_(True),
                )
                .order_by(IntegrationSecret.key_version.desc())
            )
        ).scalars().all()
        for cred in cred_rows:
            if cred.expires_at is not None and cred.expires_at <= now:
                continue
            if cred.provider == "pagerduty" and pagerduty_routing_key is None:
                pagerduty_routing_key = decrypt_secret(
                    cred.secret_enc, settings.secret_encryption_key
                )
            elif cred.provider == "github_api" and github_token is None:
                github_token = decrypt_secret(cred.secret_enc, settings.secret_encryption_key)

        trace_id = row.trace_id
        title = row.title
        severity = row.severity
        hypothesis = row.root_cause_hypothesis or ""
        recommended_steps = list(row.recommended_steps or [])
        proposed_action = row.proposed_action or "post_slack_alert"

        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="incident.approve",
                resource_type="incident",
                resource_id=row.id,
                details_json={"proposed_action": proposed_action},
            )
        )

    # External HTTP dispatch runs strictly OUTSIDE any open PostgreSQL transaction.
    dispatch_started = datetime.now(UTC)
    t0 = time.perf_counter()
    dispatch_error: str | None = None
    outcome: DispatchOutcome | None = None

    try:
        outcome = await dispatch_incident_action(
            action=proposed_action,
            incident_id=str(incident_id),
            title=title,
            severity=severity,
            summary=hypothesis,
            recommended_steps=recommended_steps,
            approved_by=ctx.email,
            dry_run=settings.dry_run_side_effects,
            slack_webhook_url=slack_webhook_url,
            oncall_webhook_url=oncall_webhook_url,
            pagerduty_routing_key=pagerduty_routing_key,
            github_token=github_token,
            github_repo=github_repo,
            raw_payload=raw_payload,
        )
    except (httpx.HTTPError, ValueError) as exc:
        dispatch_error = f"{type(exc).__name__}: {exc}"

    dispatch_ms = Decimal(str(round((time.perf_counter() - t0) * 1000, 2)))
    done_at = datetime.now(UTC)
    dispatch_mode = outcome.mode if outcome else "failed"
    dispatch_channel = outcome.channel if outcome else "none"

    # Tx 2: Record dispatch span and either transition approved -> dispatched or record failure.
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        if dispatch_error is not None:
            session.add(
                TraceSpan(
                    tenant_id=ctx.tenant_id,
                    trace_id=trace_id,
                    span_name="approval.dispatch",
                    status="error",
                    started_at=dispatch_started,
                    duration_ms=max(dispatch_ms, Decimal("0.01")),
                    metadata_json={
                        "approved_by": str(ctx.user_id),
                        "error": dispatch_error[:500],
                    },
                )
            )
            session.add(
                AuditLog(
                    tenant_id=ctx.tenant_id,
                    actor_user_id=ctx.user_id,
                    action="incident.dispatch_failed",
                    resource_type="incident",
                    resource_id=incident_id,
                    details_json={"error": dispatch_error[:500]},
                )
            )
        else:
            await session.execute(
                update(Incident)
                .where(Incident.id == incident_id, Incident.status == "approved")
                .values(status="dispatched", updated_at=done_at)
            )
            session.add(
                TraceSpan(
                    tenant_id=ctx.tenant_id,
                    trace_id=trace_id,
                    span_name="approval.dispatch",
                    status="ok",
                    started_at=dispatch_started,
                    duration_ms=max(dispatch_ms, Decimal("0.01")),
                    metadata_json={
                        "approved_by": str(ctx.user_id),
                        "mode": dispatch_mode,
                        "channel": dispatch_channel,
                    },
                )
            )

    if settings.otel_exporter_otlp_endpoint:
        await export_otlp_spans(
            endpoint=settings.otel_exporter_otlp_endpoint,
            service_name="opsbridge-api",
            service_namespace=settings.otel_service_namespace,
            trace_id=trace_id,
            tenant_id=ctx.tenant_id,
            spans=[
                {
                    "span_name": "approval.dispatch",
                    "status": "error" if dispatch_error else "ok",
                    "started_at": dispatch_started,
                    "duration_ms": max(dispatch_ms, Decimal("0.01")),
                }
            ],
        )

    if dispatch_error is not None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Incident approved, but outbound channel dispatch failed",
        )

    return ApprovalResponse(
        id=incident_id,
        status="dispatched",
        action=proposed_action,
        mode=dispatch_mode,
        channel=dispatch_channel,
        approved_by=ctx.user_id,
    )


@router.post("/{incident_id}/reject", response_model=ApprovalResponse)
async def reject_incident(
    incident_id: UUID,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
) -> ApprovalResponse:
    now = datetime.now(UTC)
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        row = (
            await session.execute(
                update(Incident)
                .where(Incident.id == incident_id, Incident.status == "awaiting_approval")
                .values(
                    status="rejected",
                    approved_by=ctx.user_id,
                    approved_at=now,
                    updated_at=now,
                )
                .returning(Incident)
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Incident not found or not awaiting approval",
            )

        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="incident.reject",
                resource_type="incident",
                resource_id=row.id,
                details_json={},
            )
        )

    return ApprovalResponse(
        id=incident_id,
        status="rejected",
        action="none",
        mode="cancelled",
        channel="none",
        approved_by=ctx.user_id,
    )
