"""Webhook ingestion routes for GitHub, Stripe, and Slack."""

import contextlib
import json
import time
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import or_, select

from app.metrics import (
    HMAC_FAILURES_TOTAL,
    RATE_LIMITED_TOTAL,
    WEBHOOK_INGEST_LATENCY_SECONDS,
    WEBHOOKS_DEDUPLICATED_TOTAL,
    WEBHOOKS_RECEIVED_TOTAL,
)
from app.services.hmac_verify import SignatureVerificationError, verify_webhook_signature_any
from app.services.ingestion import ingest_webhook
from app.services.rate_limit import check_rate_limit
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.crypto import decrypt_secret
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import IntegrationSecret, Tenant
from opsbridge_shared.schemas import (
    ProviderName,
    WebhookAcceptedResponse,
    WebhookDuplicateResponse,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


async def _resolve_tenant_meta(
    request: Request,
    tenant_slug: str,
    settings: Settings,
) -> tuple[UUID, str, int]:
    """Load (tenant_id, slug, rate_limit_rpm) with short-TTL Redis cache to shield Postgres."""
    redis_client = getattr(request.app.state, "redis", None)
    cache_key = f"opsbridge:tenant_meta:{tenant_slug}"

    if redis_client is not None and settings.tenant_meta_cache_ttl_seconds > 0:
        try:
            cached = await redis_client.get(cache_key)
            if cached == "__NOT_FOUND__":
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found"
                )
            if cached:
                data = json.loads(cached)
                return UUID(data["id"]), str(data["slug"]), int(data["rate_limit_rpm"])
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("tenant_meta_cache_read_failed", error=str(exc))

    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))
        ).scalar_one_or_none()

    if tenant is None:
        if redis_client is not None and settings.tenant_meta_cache_ttl_seconds > 0:
            with contextlib.suppress(Exception):
                await redis_client.setex(
                    cache_key, min(15, settings.tenant_meta_cache_ttl_seconds), "__NOT_FOUND__"
                )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")

    if redis_client is not None and settings.tenant_meta_cache_ttl_seconds > 0:
        try:
            await redis_client.setex(
                cache_key,
                settings.tenant_meta_cache_ttl_seconds,
                json.dumps(
                    {
                        "id": str(tenant.id),
                        "slug": tenant.slug,
                        "rate_limit_rpm": tenant.rate_limit_rpm,
                    }
                ),
            )
        except Exception as exc:
            logger.warning("tenant_meta_cache_write_failed", error=str(exc))

    return tenant.id, tenant.slug, tenant.rate_limit_rpm


async def _load_active_secrets(
    request: Request,
    *,
    tenant_id: UUID,
    tenant_slug: str,
    provider: ProviderName,
    settings: Settings,
) -> list[str]:
    """Load all active, non-expired secrets for dual-key zero-downtime webhook rotation."""
    now = datetime.now(UTC)
    session_factory = request.app.state.session_factory
    async with tenant_session(session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                select(IntegrationSecret)
                .where(
                    IntegrationSecret.provider == provider,
                    IntegrationSecret.active.is_(True),
                    or_(
                        IntegrationSecret.expires_at.is_(None),
                        IntegrationSecret.expires_at > now,
                    ),
                )
                .order_by(IntegrationSecret.key_version.desc())
            )
        ).scalars().all()

    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider '{provider}' is not configured for tenant '{tenant_slug}'",
        )
    return [decrypt_secret(row.secret_enc, settings.secret_encryption_key) for row in rows]


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Payload exceeds maximum allowed size of {max_bytes} bytes",
                )
        except ValueError:
            pass

    raw_body = await request.body()
    if len(raw_body) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Payload exceeds maximum allowed size of {max_bytes} bytes",
        )
    return raw_body


def _parse_json_body(raw_body: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        ) from exc
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object",
        )
    return parsed


async def _handle_webhook(
    *,
    request: Request,
    response: Response,
    tenant_slug: str,
    provider: ProviderName,
    settings: Settings,
) -> WebhookAcceptedResponse | WebhookDuplicateResponse | dict[str, str]:
    ingest_started = datetime.now(UTC)
    perf_start = time.perf_counter()
    trace_id = uuid4()

    raw_body = await _read_bounded_body(request, settings.webhook_max_body_bytes)

    # Pre-DB coarse slug guard protects Postgres from floods of nonexistent-tenant slugs.
    pre_rl = await check_rate_limit(
        request.app.state.redis,
        f"slug_pre:{tenant_slug}",
        max(settings.rate_limit_default_rpm * 4, 240),
    )
    if not pre_rl.allowed:
        RATE_LIMITED_TOTAL.labels(tenant_slug=tenant_slug).inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(pre_rl.retry_after_seconds)},
        )

    tenant_id, resolved_slug, tenant_rpm = await _resolve_tenant_meta(
        request, tenant_slug, settings
    )

    # Per-tenant rate limit enforced BEFORE querying/decrypting integration secrets.
    rl = await check_rate_limit(request.app.state.redis, resolved_slug, tenant_rpm)
    if not rl.allowed:
        RATE_LIMITED_TOTAL.labels(tenant_slug=resolved_slug).inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Tenant rate limit exceeded",
            headers={"Retry-After": str(rl.retry_after_seconds)},
        )

    secrets = await _load_active_secrets(
        request,
        tenant_id=tenant_id,
        tenant_slug=resolved_slug,
        provider=provider,
        settings=settings,
    )

    # Verify HMAC signature strictly over RAW bytes against all active rotation keys.
    try:
        verify_webhook_signature_any(
            provider=provider,
            raw_body=raw_body,
            secrets=secrets,
            github_signature=request.headers.get("x-hub-signature-256"),
            stripe_signature=request.headers.get("stripe-signature"),
            slack_signature=request.headers.get("x-slack-signature"),
            slack_timestamp=request.headers.get("x-slack-request-timestamp"),
            tolerance_seconds=settings.webhook_timestamp_tolerance_seconds,
        )
    except SignatureVerificationError as exc:
        HMAC_FAILURES_TOTAL.labels(
            provider=provider, tenant_slug=resolved_slug, reason=exc.reason
        ).inc()
        logger.warning(
            "webhook_signature_rejected",
            provider=provider,
            tenant_slug=resolved_slug,
            reason=exc.reason,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    payload = _parse_json_body(raw_body)

    # Slack Events API url_verification handshake (already signature-verified).
    if provider == "slack" and payload.get("type") == "url_verification":
        return {"challenge": str(payload.get("challenge", ""))}

    # Provider-specific idempotency delivery key & event type.
    if provider == "github":
        delivery_id = request.headers.get("x-github-delivery", "").strip()
        event_type = request.headers.get("x-github-event", "unknown").strip()
    elif provider == "stripe":
        delivery_id = str(payload.get("id", "")).strip()
        event_type = str(payload.get("type", "unknown")).strip()
    else:  # slack
        delivery_id = str(payload.get("event_id", "")).strip()
        event_obj = payload.get("event")
        event_type = (
            str(event_obj.get("type", "unknown"))
            if isinstance(event_obj, dict)
            else str(payload.get("type", "unknown"))
        )

    if not delivery_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing idempotency delivery ID for provider '{provider}'",
        )

    result = await ingest_webhook(
        session_factory=request.app.state.session_factory,
        redis_client=request.app.state.redis,
        settings=settings,
        tenant_id=tenant_id,
        provider=provider,
        delivery_id=delivery_id,
        event_type=event_type,
        headers=dict(request.headers),
        payload=payload,
        trace_id=trace_id,
        ingest_started_at=ingest_started,
    )

    WEBHOOK_INGEST_LATENCY_SECONDS.labels(provider=provider).observe(
        time.perf_counter() - perf_start
    )

    if result.duplicate:
        WEBHOOKS_DEDUPLICATED_TOTAL.labels(provider=provider, tenant_slug=resolved_slug).inc()
        response.status_code = status.HTTP_200_OK
        logger.info(
            "webhook_duplicate_suppressed",
            provider=provider,
            tenant_slug=resolved_slug,
            delivery_id=delivery_id,
        )
        return WebhookDuplicateResponse(delivery_id=delivery_id)

    assert result.webhook_id is not None
    WEBHOOKS_RECEIVED_TOTAL.labels(provider=provider, tenant_slug=resolved_slug).inc()
    response.status_code = status.HTTP_202_ACCEPTED
    logger.info(
        "webhook_accepted",
        provider=provider,
        tenant_slug=resolved_slug,
        delivery_id=delivery_id,
        event_type=event_type,
        webhook_id=str(result.webhook_id),
        trace_id=str(result.trace_id),
    )
    return WebhookAcceptedResponse(webhook_id=result.webhook_id, trace_id=result.trace_id)


@router.post("/github/{tenant_slug}")
async def receive_github_webhook(
    tenant_slug: str,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookAcceptedResponse | WebhookDuplicateResponse | dict[str, str]:
    return await _handle_webhook(
        request=request,
        response=response,
        tenant_slug=tenant_slug,
        provider="github",
        settings=settings,
    )


@router.post("/stripe/{tenant_slug}")
async def receive_stripe_webhook(
    tenant_slug: str,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookAcceptedResponse | WebhookDuplicateResponse | dict[str, str]:
    return await _handle_webhook(
        request=request,
        response=response,
        tenant_slug=tenant_slug,
        provider="stripe",
        settings=settings,
    )


@router.post("/slack/{tenant_slug}")
async def receive_slack_webhook(
    tenant_slug: str,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookAcceptedResponse | WebhookDuplicateResponse | dict[str, str]:
    return await _handle_webhook(
        request=request,
        response=response,
        tenant_slug=tenant_slug,
        provider="slack",
        settings=settings,
    )
