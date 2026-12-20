"""Durable, idempotent webhook ingestion with transactional outbox + trace span."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from opsbridge_shared.config import Settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import Deployment, OutboxEvent, TraceSpan, Webhook
from opsbridge_shared.schemas import JobEnvelope, ProviderName

logger = get_logger(__name__)

REDACTED_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "proxy-authorization",
        "x-hub-signature",
        "x-hub-signature-256",
        "stripe-signature",
        "x-slack-signature",
        "x-forwarded-for",
        "x-real-ip",
    }
)

_SENSITIVE_PAYLOAD_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "private_key",
        "authorization",
    }
)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Strip sensitive auth, signature, IP, and cookie headers before storing metadata."""
    cleaned: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() in REDACTED_HEADERS:
            cleaned[key.lower()] = "[REDACTED]"
        else:
            cleaned[key.lower()] = value
    return cleaned


def scrub_sensitive_payload(value: Any) -> Any:
    """Recursively mask explicit credential fields in stored JSONB webhook payloads."""
    if isinstance(value, dict):
        return {
            k: (
                "[REDACTED]"
                if str(k).lower() in _SENSITIVE_PAYLOAD_KEYS
                else scrub_sensitive_payload(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_sensitive_payload(item) for item in value]
    return value


def extract_github_deployment(
    *,
    tenant_id: UUID,
    event_type: str,
    payload: dict[str, Any],
) -> Deployment | None:
    """Build a Deployment record from GitHub deployment/deployment_status/workflow_run webhooks."""
    repo_obj = payload.get("repository")
    repo_name = (
        str(repo_obj.get("name", "unknown")) if isinstance(repo_obj, dict) else "unknown"
    )
    sender_obj = payload.get("sender")
    actor = str(sender_obj.get("login")) if isinstance(sender_obj, dict) else None

    if event_type in ("deployment", "deployment_status") and isinstance(
        payload.get("deployment"), dict
    ):
        dep = payload["deployment"]
        env_name = str(dep.get("environment") or "production")[:64]
        commit_sha = str(dep.get("sha") or "unknown")[:64]
        raw_state = (
            str(payload.get("deployment_status", {}).get("state", "started"))
            if event_type == "deployment_status"
            else "started"
        ).lower()
        status_map = {
            "success": "succeeded",
            "failure": "failed",
            "error": "failed",
            "inactive": "rolled_back",
        }
        return Deployment(
            tenant_id=tenant_id,
            service=repo_name[:128],
            environment=env_name,
            commit_sha=commit_sha,
            status=status_map.get(raw_state, "started"),
            actor=actor[:128] if actor else None,
            metadata_json={"event_type": event_type, "raw_state": raw_state},
        )

    if event_type == "workflow_run" and isinstance(payload.get("workflow_run"), dict):
        wf = payload["workflow_run"]
        conclusion = str(wf.get("conclusion") or "").lower()
        status_str = (
            "succeeded"
            if conclusion == "success"
            else "failed"
            if conclusion in ("failure", "timed_out", "cancelled")
            else "started"
        )
        return Deployment(
            tenant_id=tenant_id,
            service=str(wf.get("name") or repo_name)[:128],
            environment="production",
            commit_sha=str(wf.get("head_sha") or "unknown")[:64],
            status=status_str,
            actor=actor[:128] if actor else None,
            metadata_json={"event_type": event_type, "conclusion": conclusion},
        )
    return None


@dataclass(frozen=True, slots=True)
class IngestResult:
    duplicate: bool
    webhook_id: UUID | None
    trace_id: UUID
    delivery_id: str


async def ingest_webhook(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    tenant_id: UUID,
    provider: ProviderName,
    delivery_id: str,
    event_type: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    trace_id: UUID | None = None,
    ingest_started_at: datetime | None = None,
) -> IngestResult:
    """Persist webhook + outbox event + gateway span atomically, then best-effort XADD."""
    tx_trace_id = trace_id or uuid4()
    started_at = ingest_started_at or datetime.now(UTC)
    safe_headers = redact_headers(headers)
    safe_payload = scrub_sensitive_payload(payload)

    outbox_id: UUID | None = None
    webhook_id: UUID | None = None
    envelope_json: str | None = None

    async with tenant_session(session_factory, tenant_id) as session:
        stmt = (
            pg_insert(Webhook)
            .values(
                tenant_id=tenant_id,
                provider=provider,
                external_delivery_id=delivery_id,
                event_type=event_type,
                signature_valid=True,
                raw_headers=safe_headers,
                raw_payload=safe_payload,
                trace_id=tx_trace_id,
                status="received",
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "provider", "external_delivery_id"]
            )
            .returning(Webhook.id)
        )
        webhook_id = (await session.execute(stmt)).scalar_one_or_none()
        if webhook_id is None:
            return IngestResult(
                duplicate=True,
                webhook_id=None,
                trace_id=tx_trace_id,
                delivery_id=delivery_id,
            )

        envelope = JobEnvelope(
            webhook_id=webhook_id,
            tenant_id=tenant_id,
            provider=provider,
            event_type=event_type,
            trace_id=tx_trace_id,
            attempt=0,
            enqueued_at=datetime.now(UTC),
        )
        envelope_json = envelope.model_dump_json()

        outbox = OutboxEvent(
            tenant_id=tenant_id,
            webhook_id=webhook_id,
            trace_id=tx_trace_id,
            stream_name=settings.stream_name,
            payload=envelope.model_dump(mode="json"),
            status="pending",
        )
        session.add(outbox)
        await session.flush()
        outbox_id = outbox.id

        if provider == "github":
            deployment = extract_github_deployment(
                tenant_id=tenant_id, event_type=event_type, payload=payload
            )
            if deployment is not None:
                session.add(deployment)

        duration_ms = Decimal(
            str(round((datetime.now(UTC) - started_at).total_seconds() * 1000, 2))
        )
        session.add(
            TraceSpan(
                tenant_id=tenant_id,
                trace_id=tx_trace_id,
                span_name="gateway.ingest",
                status="ok",
                started_at=started_at,
                duration_ms=max(duration_ms, Decimal("0.01")),
                metadata_json={
                    "provider": provider,
                    "event_type": event_type,
                    "delivery_id": delivery_id,
                },
            )
        )

    # Best-effort immediate enqueue; if Redis blips, the worker outbox sweeper publishes safely.
    assert webhook_id is not None and outbox_id is not None and envelope_json is not None
    try:
        await redis_client.xadd(settings.stream_name, {"envelope": envelope_json})
        async with tenant_session(session_factory, tenant_id) as session:
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == outbox_id)
                .values(status="published", published_at=datetime.now(UTC))
            )
            await session.execute(
                update(Webhook)
                .where(Webhook.id == webhook_id, Webhook.status == "received")
                .values(status="queued")
            )
    except Exception:
        logger.warning(
            "outbox_fast_publish_failed_will_sweep",
            outbox_id=str(outbox_id),
            webhook_id=str(webhook_id),
            trace_id=str(tx_trace_id),
        )

    return IngestResult(
        duplicate=False,
        webhook_id=webhook_id,
        trace_id=tx_trace_id,
        delivery_id=delivery_id,
    )
