"""Tenant integration settings, dual-key secret rotation, user RBAC, and audit log routes."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import desc, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.auth import AuthContext, hash_password, require_role
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.crypto import encrypt_secret, mask_secret
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import (
    AuditLog,
    AuthIdentity,
    Deployment,
    IntegrationSecret,
    Tenant,
    User,
)
from opsbridge_shared.network import is_safe_outbound_https_url
from opsbridge_shared.schemas import CredentialProviderName, RoleName

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


class IntegrationRead(BaseModel):
    provider: CredentialProviderName
    webhook_path: str
    secret_hint: str
    key_version: int
    active: bool
    expires_at: datetime | None
    created_at: datetime


class TenantSettingsResponse(BaseModel):
    tenant_slug: str
    tenant_name: str
    plan: str
    rate_limit_rpm: int
    slack_webhook_configured: bool
    slack_webhook_hint: str | None
    oncall_webhook_configured: bool
    oncall_webhook_hint: str | None
    pagerduty_configured: bool
    github_api_configured: bool
    github_repo: str | None
    auto_dispatch_enabled: bool
    integrations: list[IntegrationRead]


class TenantConfigUpdateRequest(BaseModel):
    slack_webhook_url: str | None = Field(default=None, max_length=512)
    oncall_webhook_url: str | None = Field(default=None, max_length=512)
    github_repo: str | None = Field(default=None, max_length=200)
    auto_dispatch_enabled: bool | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=10, le=10_000)


class RotateSecretRequest(BaseModel):
    new_secret: str | None = Field(default=None, min_length=16, max_length=256)
    grace_hours: int = Field(default=24, ge=0, le=168)


class RotateSecretResponse(BaseModel):
    provider: CredentialProviderName
    secret_hint: str
    key_version: int
    grace_hours: int
    new_secret_plaintext_once: str


class DeploymentCreateRequest(BaseModel):
    service: str = Field(min_length=1, max_length=128)
    environment: str = Field(default="production", min_length=1, max_length=64)
    commit_sha: str = Field(min_length=4, max_length=64)
    status: str = Field(default="succeeded", pattern="^(started|succeeded|failed|rolled_back)$")
    actor: str | None = Field(default=None, max_length=128)
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class DeploymentRead(BaseModel):
    id: UUID
    service: str
    environment: str
    commit_sha: str
    status: str
    actor: str | None
    deployed_at: datetime


class UserRead(BaseModel):
    id: UUID
    email: str
    role: RoleName
    is_active: bool
    token_version: int
    last_login_at: datetime | None
    created_at: datetime


class CreateUserRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)
    role: RoleName


class UpdateUserRequest(BaseModel):
    role: RoleName | None = None
    is_active: bool | None = None


class AuditLogRead(BaseModel):
    id: UUID
    actor_user_id: UUID | None
    action: str
    resource_type: str
    resource_id: UUID | None
    details_json: dict[str, Any]
    created_at: datetime


def _mask_url_hint(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    clean = raw_url.strip()
    if len(clean) <= 12:
        return "https://***"
    return f"{clean[:24]}...{clean[-6:]}"


@router.get("/integrations", response_model=TenantSettingsResponse)
async def get_integrations(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
) -> TenantSettingsResponse:
    now = datetime.now(UTC)
    async with request.app.state.session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))
        ).scalar_one()

    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        rows = (
            await session.execute(
                select(IntegrationSecret)
                .where(
                    IntegrationSecret.active.is_(True),
                    or_(
                        IntegrationSecret.expires_at.is_(None),
                        IntegrationSecret.expires_at > now,
                    ),
                )
                .order_by(IntegrationSecret.provider.asc(), IntegrationSecret.key_version.desc())
            )
        ).scalars().all()

        cfg = tenant.config_json if isinstance(tenant.config_json, dict) else {}
        slack_url = cfg.get("slack_webhook_url")
        oncall_url = cfg.get("oncall_webhook_url")
        active_providers = {row.provider for row in rows}
        return TenantSettingsResponse(
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            plan=tenant.plan,
            rate_limit_rpm=tenant.rate_limit_rpm,
            slack_webhook_configured=bool(isinstance(slack_url, str) and slack_url),
            slack_webhook_hint=_mask_url_hint(slack_url),
            oncall_webhook_configured=bool(isinstance(oncall_url, str) and oncall_url),
            oncall_webhook_hint=_mask_url_hint(oncall_url),
            pagerduty_configured="pagerduty" in active_providers,
            github_api_configured="github_api" in active_providers,
            github_repo=str(cfg["github_repo"]) if cfg.get("github_repo") else None,
            auto_dispatch_enabled=bool(cfg.get("auto_dispatch_enabled", False)),
            integrations=[
                IntegrationRead(
                    provider=row.provider,  # type: ignore[arg-type]
                    webhook_path=(
                        f"/webhooks/{row.provider}/{tenant.slug}"
                        if row.provider in ("github", "stripe", "slack")
                        else f"outbound:{row.provider}"
                    ),
                    secret_hint=row.secret_hint,
                    key_version=row.key_version,
                    active=row.active,
                    expires_at=row.expires_at,
                    created_at=row.created_at,
                )
                for row in rows
            ],
        )


@router.put("/tenant", response_model=TenantSettingsResponse)
async def update_tenant_config(
    body: TenantConfigUpdateRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
) -> TenantSettingsResponse:
    """Admin-only tenant outbound notification, rate limit, and automation config update."""
    async with request.app.state.session_factory() as session, session.begin():
        tenant = (
            await session.execute(
                select(Tenant).where(Tenant.id == ctx.tenant_id).with_for_update()
            )
        ).scalar_one()
        cfg = dict(tenant.config_json) if isinstance(tenant.config_json, dict) else {}

        if body.slack_webhook_url is not None:
            cleaned_url = body.slack_webhook_url.strip()
            if cleaned_url == "":
                cfg.pop("slack_webhook_url", None)
            else:
                if not is_safe_outbound_https_url(cleaned_url):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid Slack webhook URL (must be public HTTPS)",
                    )
                cfg["slack_webhook_url"] = cleaned_url

        if body.oncall_webhook_url is not None:
            cleaned_oncall = body.oncall_webhook_url.strip()
            if cleaned_oncall == "":
                cfg.pop("oncall_webhook_url", None)
            else:
                if not is_safe_outbound_https_url(cleaned_oncall):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid on-call webhook URL (must be public HTTPS)",
                    )
                cfg["oncall_webhook_url"] = cleaned_oncall

        if body.github_repo is not None:
            cleaned_repo = body.github_repo.strip()
            if cleaned_repo:
                cfg["github_repo"] = cleaned_repo
            else:
                cfg.pop("github_repo", None)

        if body.auto_dispatch_enabled is not None:
            cfg["auto_dispatch_enabled"] = body.auto_dispatch_enabled

        if body.rate_limit_rpm is not None:
            tenant.rate_limit_rpm = body.rate_limit_rpm

        tenant.config_json = cfg
        tenant_slug = tenant.slug

    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="tenant.config_updated",
                resource_type="tenant",
                resource_id=ctx.tenant_id,
                details_json={
                    "slack_updated": body.slack_webhook_url is not None,
                    "github_repo": body.github_repo,
                    "auto_dispatch_enabled": body.auto_dispatch_enabled,
                    "rate_limit_rpm": body.rate_limit_rpm,
                },
            )
        )

    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        try:
            await redis_client.delete(f"opsbridge:tenant_meta:{tenant_slug}")
        except Exception as exc:
            logger.warning("tenant_meta_cache_invalidate_failed", error=str(exc))

    return await get_integrations(request, ctx)


@router.post("/integrations/{provider}/rotate", response_model=RotateSecretResponse)
async def rotate_integration_secret(
    provider: CredentialProviderName,
    body: RotateSecretRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RotateSecretResponse:
    """Admin-only zero-downtime dual-key webhook secret rotation with configurable grace window."""
    now = datetime.now(UTC)
    plaintext = body.new_secret or f"whsec_{secrets.token_hex(16)}"
    encrypted = encrypt_secret(plaintext, settings.secret_encryption_key)
    hint = mask_secret(plaintext)

    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        max_ver = (
            await session.execute(
                select(func.coalesce(func.max(IntegrationSecret.key_version), 0)).where(
                    IntegrationSecret.provider == provider
                )
            )
        ).scalar_one()
        next_version = int(max_ver) + 1

        if body.grace_hours > 0:
            grace_deadline = now + timedelta(hours=body.grace_hours)
            await session.execute(
                update(IntegrationSecret)
                .where(
                    IntegrationSecret.provider == provider,
                    IntegrationSecret.active.is_(True),
                )
                .values(expires_at=func.coalesce(IntegrationSecret.expires_at, grace_deadline))
            )
        else:
            await session.execute(
                update(IntegrationSecret)
                .where(
                    IntegrationSecret.provider == provider,
                    IntegrationSecret.active.is_(True),
                )
                .values(active=False, expires_at=now)
            )

        new_row = IntegrationSecret(
            tenant_id=ctx.tenant_id,
            provider=provider,
            secret_enc=encrypted,
            secret_hint=hint,
            key_version=next_version,
            active=True,
            expires_at=None,
        )
        session.add(new_row)
        await session.flush()

        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="secret.rotate",
                resource_type="integration_secret",
                resource_id=new_row.id,
                details_json={
                    "provider": provider,
                    "key_version": next_version,
                    "grace_hours": body.grace_hours,
                    "secret_hint": hint,
                },
            )
        )

        return RotateSecretResponse(
            provider=provider,
            secret_hint=hint,
            key_version=next_version,
            grace_hours=body.grace_hours,
            new_secret_plaintext_once=plaintext,
        )


@router.get("/users", response_model=list[UserRead])
async def list_users(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
) -> list[UserRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        rows = (
            await session.execute(select(User).order_by(User.created_at.asc()))
        ).scalars().all()
        return [
            UserRead(
                id=u.id,
                email=u.email,
                role=u.role,  # type: ignore[arg-type]
                is_active=u.is_active,
                token_version=u.token_version,
                last_login_at=u.last_login_at,
                created_at=u.created_at,
            )
            for u in rows
        ]


@router.post("/users", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: CreateUserRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
) -> UserRead:
    normalized_email = body.email.lower()
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        user = User(
            tenant_id=ctx.tenant_id,
            email=normalized_email,
            password_hash=hash_password(body.password),
            role=body.role,
            is_active=True,
            token_version=1,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User with this email already exists in tenant",
            ) from exc

        await session.execute(
            pg_insert(AuthIdentity)
            .values(email=normalized_email, tenant_id=ctx.tenant_id, user_id=user.id)
            .on_conflict_do_nothing(index_elements=["email"])
        )

        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="user.create",
                resource_type="user",
                resource_id=user.id,
                details_json={"email": normalized_email, "role": body.role},
            )
        )
        return UserRead(
            id=user.id,
            email=user.email,
            role=user.role,  # type: ignore[arg-type]
            is_active=user.is_active,
            token_version=user.token_version,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )


@router.patch("/users/{user_id}", response_model=UserRead)
async def update_user(
    user_id: UUID,
    body: UpdateUserRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
) -> UserRead:
    if user_id == ctx.user_id and (
        body.is_active is False or (body.role is not None and body.role != "admin")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admins cannot deactivate or demote their own account",
        )

    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        user = (
            await session.execute(select(User).where(User.id == user_id).with_for_update())
        ).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        revoked = False
        if body.role is not None and body.role != user.role:
            user.role = body.role
            revoked = True
        if body.is_active is not None and body.is_active != user.is_active:
            user.is_active = body.is_active
            if not body.is_active:
                revoked = True
        if revoked:
            user.token_version += 1

        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="user.update",
                resource_type="user",
                resource_id=user.id,
                details_json={
                    "role": user.role,
                    "is_active": user.is_active,
                    "token_revoked": revoked,
                },
            )
        )
        return UserRead(
            id=user.id,
            email=user.email,
            role=user.role,  # type: ignore[arg-type]
            is_active=user.is_active,
            token_version=user.token_version,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )


@router.get("/audit-logs", response_model=list[AuditLogRead])
async def list_audit_logs(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLogRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        rows = (
            await session.execute(
                select(AuditLog)
                .order_by(desc(AuditLog.created_at))
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
        return [
            AuditLogRead(
                id=row.id,
                actor_user_id=row.actor_user_id,
                action=row.action,
                resource_type=row.resource_type,
                resource_id=row.resource_id,
                details_json=row.details_json,
                created_at=row.created_at,
            )
            for row in rows
        ]


@router.get("/deployments", response_model=list[DeploymentRead])
async def list_deployments(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
    service: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
) -> list[DeploymentRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        stmt = select(Deployment).order_by(desc(Deployment.deployed_at)).limit(limit)
        if service:
            stmt = stmt.where(Deployment.service == service)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            DeploymentRead(
                id=r.id,
                service=r.service,
                environment=r.environment,
                commit_sha=r.commit_sha,
                status=r.status,
                actor=r.actor,
                deployed_at=r.deployed_at,
            )
            for r in rows
        ]


@router.post("/deployments", response_model=DeploymentRead, status_code=status.HTTP_201_CREATED)
async def record_deployment(
    body: DeploymentCreateRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
) -> DeploymentRead:
    """Record a service deployment event so AI triage can correlate incidents with rollouts."""
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        row = Deployment(
            tenant_id=ctx.tenant_id,
            service=body.service.strip(),
            environment=body.environment.strip(),
            commit_sha=body.commit_sha.strip(),
            status=body.status,
            actor=body.actor or ctx.email,
            metadata_json=body.metadata_json,
        )
        session.add(row)
        await session.flush()
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="deployment.recorded",
                resource_type="deployment",
                resource_id=row.id,
                details_json={"service": row.service, "commit_sha": row.commit_sha},
            )
        )
        return DeploymentRead(
            id=row.id,
            service=row.service,
            environment=row.environment,
            commit_sha=row.commit_sha,
            status=row.status,
            actor=row.actor,
            deployed_at=row.deployed_at,
        )
