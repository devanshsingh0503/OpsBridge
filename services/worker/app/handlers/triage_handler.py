"""Idempotent webhook -> incident -> grounded AI triage handler with split transactions."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import desc, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.orchestrator import OrchestrationOutcome, run_triage_orchestration
from app.ai.provider import build_llm_provider
from app.ai.tools import TenantToolRegistry
from app.integrations.notifier import dispatch_incident_action
from app.metrics import (
    WORKER_LLM_COST_USD_TOTAL,
    WORKER_LLM_REQUESTS_TOTAL,
    WORKER_LLM_TOKENS_TOTAL,
)
from app.rag.embedder import build_embedding_provider
from app.rag.hybrid_search import RetrievedChunk, hybrid_search_runbooks
from app.reliability.retry import (
    PermanentJobError,
    classify_http_error,
    is_permanent_error,
)
from opsbridge_shared.config import get_settings
from opsbridge_shared.crypto import decrypt_secret
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import (
    Deployment,
    DLQItem,
    Incident,
    IntegrationSecret,
    Tenant,
    TraceSpan,
    Webhook,
)
from opsbridge_shared.network import is_safe_outbound_https_url
from opsbridge_shared.schemas import JobEnvelope
from opsbridge_shared.telemetry import export_otlp_spans

logger = get_logger(__name__)

_FINALIZED_INCIDENT_STATUSES = frozenset(
    {"awaiting_approval", "approved", "rejected", "dispatched", "auto_resolved"}
)


def derive_incident_title(provider: str, event_type: str, payload: dict[str, Any]) -> str:
    """Extract a human-readable incident title from provider webhook payload."""
    if provider == "github":
        issue = payload.get("issue")
        if isinstance(issue, dict) and issue.get("title"):
            return f"[GitHub] {str(issue['title'])[:260]}"
        repo = payload.get("repository", {})
        repo_name = repo.get("full_name", "repo") if isinstance(repo, dict) else "repo"
        return f"[GitHub] {event_type} on {repo_name}"[:300]

    if provider == "stripe":
        data_obj = payload.get("data", {}).get("object", {})
        if isinstance(data_obj, dict):
            failure = data_obj.get("last_payment_error") or {}
            msg = failure.get("message") if isinstance(failure, dict) else None
            if msg:
                return f"[Stripe] {event_type}: {str(msg)[:240]}"
        return f"[Stripe] {event_type} ({payload.get('id', 'event')})"[:300]

    if provider == "slack":
        event = payload.get("event", {})
        if isinstance(event, dict) and event.get("text"):
            return f"[Slack] {str(event['text'])[:260]}"
        return f"[Slack] {event_type}"[:300]

    return f"[{provider}] {event_type}"[:300]


async def _resolve_dlq_for_job(
    session: AsyncSession,
    *,
    webhook_id: UUID,
    dlq_item_id: UUID | None,
    resolved_at: datetime,
) -> None:
    """Mark replayed and any open/replaying DLQ entries for this webhook resolved."""
    if dlq_item_id is not None:
        await session.execute(
            update(DLQItem)
            .where(DLQItem.id == dlq_item_id)
            .values(status="resolved", resolved_at=resolved_at)
        )
    await session.execute(
        update(DLQItem)
        .where(
            DLQItem.webhook_id == webhook_id,
            DLQItem.status.in_(("open", "replaying")),
        )
        .values(status="resolved", resolved_at=resolved_at)
    )


async def handle_job(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    envelope: JobEnvelope,
    run_ai_triage: bool = True,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Create incident idempotently, run AI triage OUTSIDE DB tx, and persist outcome.

    Returns outcome tag: 'processed' or 'idempotent_skip'.
    """
    started_at = datetime.now(UTC)
    settings = get_settings()

    # Tx 1: Claim webhook, upsert incident, and load channel config BEFORE HTTP calls.
    incident_id: UUID
    incident_title: str
    raw_payload: dict[str, Any]
    slack_webhook_url: str | None = None
    oncall_webhook_url: str | None = None
    github_repo: str | None = None
    pagerduty_routing_key: str | None = None
    github_token: str | None = None

    async with tenant_session(session_factory, envelope.tenant_id) as session:
        webhook = (
            await session.execute(select(Webhook).where(Webhook.id == envelope.webhook_id))
        ).scalar_one_or_none()
        if webhook is None:
            raise PermanentJobError(f"Webhook {envelope.webhook_id} not found for tenant")

        tenant = (
            await session.execute(select(Tenant).where(Tenant.id == envelope.tenant_id))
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
        now_utc = datetime.now(UTC)
        for cred in cred_rows:
            if cred.expires_at is not None and cred.expires_at <= now_utc:
                continue
            if cred.provider == "pagerduty" and pagerduty_routing_key is None:
                pagerduty_routing_key = decrypt_secret(
                    cred.secret_enc, settings.secret_encryption_key
                )
            elif cred.provider == "github_api" and github_token is None:
                github_token = decrypt_secret(cred.secret_enc, settings.secret_encryption_key)

        await session.execute(
            update(Webhook)
            .where(Webhook.id == webhook.id)
            .values(status="processing", attempts=envelope.attempt + 1)
        )

        title = derive_incident_title(
            envelope.provider,
            envelope.event_type,
            webhook.raw_payload,
        )

        # Idempotent 1:1 incident creation guarded by UNIQUE(webhook_id).
        await session.execute(
            pg_insert(Incident)
            .values(
                tenant_id=envelope.tenant_id,
                webhook_id=webhook.id,
                trace_id=envelope.trace_id,
                title=title,
                status="triaging" if run_ai_triage else "pending_triage",
            )
            .on_conflict_do_nothing(index_elements=["webhook_id"])
        )
        incident = (
            await session.execute(select(Incident).where(Incident.webhook_id == webhook.id))
        ).scalar_one()

        if incident.status in _FINALIZED_INCIDENT_STATUSES:
            now = datetime.now(UTC)
            await session.execute(
                update(Webhook)
                .where(Webhook.id == webhook.id)
                .values(status="processed", processed_at=now)
            )
            await _resolve_dlq_for_job(
                session,
                webhook_id=webhook.id,
                dlq_item_id=envelope.dlq_item_id,
                resolved_at=now,
            )
            session.add(
                TraceSpan(
                    tenant_id=envelope.tenant_id,
                    trace_id=envelope.trace_id,
                    span_name="worker.idempotent_skip",
                    status="ok",
                    started_at=started_at,
                    duration_ms=Decimal("0.01"),
                    metadata_json={
                        "incident_id": str(incident.id),
                        "incident_status": incident.status,
                    },
                )
            )
            return "idempotent_skip"

        if not run_ai_triage:
            now = datetime.now(UTC)
            await session.execute(
                update(Webhook)
                .where(Webhook.id == webhook.id)
                .values(status="processed", processed_at=now)
            )
            await _resolve_dlq_for_job(
                session,
                webhook_id=webhook.id,
                dlq_item_id=envelope.dlq_item_id,
                resolved_at=now,
            )
            duration_ms = Decimal(str(round((now - started_at).total_seconds() * 1000, 2)))
            session.add(
                TraceSpan(
                    tenant_id=envelope.tenant_id,
                    trace_id=envelope.trace_id,
                    span_name="worker.create_incident",
                    status="ok",
                    started_at=started_at,
                    duration_ms=max(duration_ms, Decimal("0.01")),
                    metadata_json={"attempt": envelope.attempt + 1, "ai_skipped": True},
                )
            )
            return "processed"

        await session.execute(
            update(Incident)
            .where(Incident.id == incident.id)
            .values(status="triaging", trace_id=envelope.trace_id, updated_at=datetime.now(UTC))
        )
        incident_id = incident.id
        incident_title = incident.title
        raw_payload = dict(webhook.raw_payload)

    # Phase 2: Run Embeddings + Hybrid Search + Deploy Lookup + LLM Loop OUTSIDE outer DB tx.
    embedder = build_embedding_provider(settings)
    llm = build_llm_provider(settings, http_client=http_client)

    async def _search(query: str, top_k: int) -> list[RetrievedChunk]:
        try:
            vecs = await embedder.embed_texts([query])
        except httpx.HTTPError as exc:
            raise classify_http_error(exc, context="embedding") from exc
        async with tenant_session(session_factory, envelope.tenant_id) as search_session:
            return await hybrid_search_runbooks(
                search_session,
                query_text=query,
                query_embedding=vecs[0],
                top_k=top_k,
            )

    async def _recent_deploys(service: str, lookback_hours: int) -> dict[str, Any]:
        cutoff = datetime.now(UTC) - timedelta(hours=lookback_hours)
        async with tenant_session(session_factory, envelope.tenant_id) as dep_session:
            stmt = (
                select(Deployment)
                .where(Deployment.deployed_at >= cutoff)
                .order_by(desc(Deployment.deployed_at))
                .limit(10)
            )
            if service and service not in ("*", "all"):
                exact_rows = (
                    await dep_session.execute(stmt.where(Deployment.service.ilike(f"%{service}%")))
                ).scalars().all()
                rows = exact_rows or (await dep_session.execute(stmt)).scalars().all()
            else:
                rows = (await dep_session.execute(stmt)).scalars().all()
            return {
                "tenant_id": str(envelope.tenant_id),
                "service_query": service,
                "lookback_hours": lookback_hours,
                "recent_deploys": [
                    {
                        "service": d.service,
                        "environment": d.environment,
                        "commit_sha": d.commit_sha,
                        "status": d.status,
                        "actor": d.actor,
                        "deployed_at": d.deployed_at.isoformat(),
                    }
                    for d in rows
                ],
            }

    registry = TenantToolRegistry(
        tenant_id=envelope.tenant_id,
        search_fn=_search,
        recent_deploy_fn=_recent_deploys,
    )

    outcome: OrchestrationOutcome
    try:
        outcome = await run_triage_orchestration(
            llm=llm,
            registry=registry,
            provider=envelope.provider,
            event_type=envelope.event_type,
            payload=raw_payload,
        )
    except Exception as ai_exc:
        classified: BaseException = (
            classify_http_error(ai_exc, context="llm")
            if isinstance(ai_exc, httpx.HTTPError)
            else ai_exc
        )
        perm = is_permanent_error(classified)
        WORKER_LLM_REQUESTS_TOTAL.labels(
            provider=envelope.provider,
            model=llm.model_name,
            status="permanent_error" if perm else "retryable_error",
        ).inc()

        async with tenant_session(session_factory, envelope.tenant_id) as err_session:
            err_session.add(
                TraceSpan(
                    tenant_id=envelope.tenant_id,
                    trace_id=envelope.trace_id,
                    span_name="llm.triage_error",
                    status="error",
                    started_at=datetime.now(UTC),
                    duration_ms=Decimal("0.01"),
                    metadata_json={
                        "error_type": type(classified).__name__,
                        "error": str(classified)[:500],
                        "permanent": perm,
                        "attempt": envelope.attempt + 1,
                    },
                )
            )
            await err_session.execute(
                update(Webhook)
                .where(Webhook.id == envelope.webhook_id, Webhook.status == "processing")
                .values(status="failed")
            )

        if classified is ai_exc:
            raise
        raise classified from ai_exc

    # Tx 2: Persist spans, triage output, webhook completion, and DLQ resolution.
    now = datetime.now(UTC)
    next_status = (
        "awaiting_approval" if outcome.result.needs_human_approval else "auto_resolved"
    )
    duration_ms = Decimal(str(round((now - started_at).total_seconds() * 1000, 2)))
    otlp_spans: list[dict[str, Any]] = []

    async with tenant_session(session_factory, envelope.tenant_id) as session:
        for span in outcome.spans:
            session.add(
                TraceSpan(
                    tenant_id=envelope.tenant_id,
                    trace_id=envelope.trace_id,
                    span_name=span.span_name,
                    status=span.status,
                    started_at=span.started_at,
                    duration_ms=span.duration_ms,
                    prompt_tokens=span.prompt_tokens,
                    completion_tokens=span.completion_tokens,
                    cost_usd=span.cost_usd,
                    metadata_json=span.metadata_json,
                )
            )
            otlp_spans.append(
                {
                    "span_name": span.span_name,
                    "status": span.status,
                    "started_at": span.started_at,
                    "duration_ms": span.duration_ms,
                    "prompt_tokens": span.prompt_tokens,
                    "completion_tokens": span.completion_tokens,
                    "cost_usd": span.cost_usd,
                }
            )

        await session.execute(
            update(Incident)
            .where(
                Incident.id == incident_id,
                Incident.status.in_(("pending_triage", "triaging", "triage_failed")),
            )
            .values(
                status=next_status,
                severity=outcome.result.severity,
                category=outcome.result.category,
                root_cause_hypothesis=outcome.result.root_cause_hypothesis,
                confidence=outcome.result.confidence,
                proposed_action=outcome.result.proposed_action,
                citations_json=[c.model_dump(mode="json") for c in outcome.result.citations],
                recommended_steps=outcome.result.recommended_steps,
                prompt_version=outcome.prompt_version,
                model_name=outcome.model_name,
                total_cost_usd=outcome.total_cost_usd,
                updated_at=now,
            )
        )
        await session.execute(
            update(Webhook)
            .where(Webhook.id == envelope.webhook_id)
            .values(status="processed", processed_at=now)
        )
        await _resolve_dlq_for_job(
            session,
            webhook_id=envelope.webhook_id,
            dlq_item_id=envelope.dlq_item_id,
            resolved_at=now,
        )

        worker_span_dur = max(duration_ms, Decimal("0.01"))
        session.add(
            TraceSpan(
                tenant_id=envelope.tenant_id,
                trace_id=envelope.trace_id,
                span_name="worker.create_incident",
                status="ok",
                started_at=started_at,
                duration_ms=worker_span_dur,
                metadata_json={
                    "attempt": envelope.attempt + 1,
                    "provider": envelope.provider,
                    "event_type": envelope.event_type,
                    "incident_status": next_status,
                    "parent_trace_id": (
                        str(envelope.parent_trace_id) if envelope.parent_trace_id else None
                    ),
                },
            )
        )
        otlp_spans.append(
            {
                "span_name": "worker.create_incident",
                "status": "ok",
                "started_at": started_at,
                "duration_ms": worker_span_dur,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": Decimal("0"),
            }
        )

    WORKER_LLM_REQUESTS_TOTAL.labels(
        provider=envelope.provider, model=outcome.model_name, status="ok"
    ).inc()
    WORKER_LLM_TOKENS_TOTAL.labels(model=outcome.model_name, token_type="prompt").inc(
        outcome.total_prompt_tokens
    )
    WORKER_LLM_TOKENS_TOTAL.labels(model=outcome.model_name, token_type="completion").inc(
        outcome.total_completion_tokens
    )
    WORKER_LLM_COST_USD_TOTAL.labels(model=outcome.model_name).inc(float(outcome.total_cost_usd))

    if settings.otel_exporter_otlp_endpoint:
        await export_otlp_spans(
            endpoint=settings.otel_exporter_otlp_endpoint,
            service_name="opsbridge-worker",
            service_namespace=settings.otel_service_namespace,
            trace_id=envelope.trace_id,
            tenant_id=envelope.tenant_id,
            spans=otlp_spans,
            http_client=http_client,
        )

    # Post-commit side-effect dispatch (strictly outside DB tx; skips approval-gated actions).
    if (
        not outcome.result.needs_human_approval
        and outcome.result.proposed_action != "auto_resolve_noise"
    ):
        try:
            await dispatch_incident_action(
                action=outcome.result.proposed_action,
                incident_id=str(incident_id),
                title=incident_title,
                severity=outcome.result.severity,
                summary=outcome.result.root_cause_hypothesis,
                recommended_steps=outcome.result.recommended_steps,
                dry_run=settings.dry_run_side_effects,
                slack_webhook_url=slack_webhook_url,
                oncall_webhook_url=oncall_webhook_url,
                pagerduty_routing_key=pagerduty_routing_key,
                github_token=github_token,
                github_repo=github_repo,
                raw_payload=raw_payload,
                http_client=http_client,
            )
        except Exception as notify_exc:
            logger.warning(
                "auto_dispatch_notification_failed",
                incident_id=str(incident_id),
                error=str(notify_exc),
            )

    logger.info(
        "job_processed",
        webhook_id=str(envelope.webhook_id),
        tenant_id=str(envelope.tenant_id),
        trace_id=str(envelope.trace_id),
        attempt=envelope.attempt + 1,
        incident_status=next_status,
    )
    return "processed"
