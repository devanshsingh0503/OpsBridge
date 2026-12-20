"""Authentication routes issuing HttpOnly JWT + double-submit CSRF cookies."""

import re
import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, update

from app.auth import (
    CSRF_COOKIE_NAME,
    DUMMY_PASSWORD_HASH,
    SESSION_COOKIE_NAME,
    AuthContext,
    create_access_token,
    decode_access_token,
    get_current_user,
    hash_password,
    revoke_jti,
    verify_neon_auth_jwt,
    verify_password,
)
from app.services.rate_limit import check_rate_limit
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.crypto import encrypt_secret, mask_secret
from opsbridge_shared.db import set_tenant_context, tenant_session
from opsbridge_shared.models import AuditLog, AuthIdentity, IntegrationSecret, Tenant, User

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
_SLUG_SAFE_RE = re.compile(r"[^a-z0-9]+")


class LoginRequest(BaseModel):
    tenant_slug: str | None = Field(default=None, max_length=64)
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class NeonExchangeRequest(BaseModel):
    token: str | None = Field(default=None, min_length=16, max_length=8192)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class MeResponse(BaseModel):
    user_id: str
    tenant_id: str
    email: str
    role: str


def _set_auth_cookies(response: Response, token: str, csrf_token: str, settings: Settings) -> None:
    max_age = settings.jwt_expire_minutes * 60
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=max_age,
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=max_age,
    )


@router.post("/login", response_model=MeResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> MeResponse:
    client_ip = request.client.host if request.client else "unknown"
    normalized_email = body.email.lower()
    clean_slug = (body.tenant_slug or "").strip()
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        rl_key = f"login:{client_ip}:{clean_slug or 'email'}:{normalized_email}"
        rl = await check_rate_limit(
            redis_client,
            rl_key,
            settings.login_rate_limit_max_attempts,
            window_seconds=settings.login_rate_limit_window_seconds,
        )
        if not rl.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts; retry later",
                headers={"Retry-After": str(rl.retry_after_seconds)},
            )

    session_factory = request.app.state.session_factory
    tenant: Tenant | None = None
    async with session_factory() as session:
        if clean_slug:
            tenant = (
                await session.execute(select(Tenant).where(Tenant.slug == clean_slug))
            ).scalar_one_or_none()
        else:
            identity = (
                await session.execute(
                    select(AuthIdentity).where(AuthIdentity.email == normalized_email)
                )
            ).scalar_one_or_none()
            if identity is not None:
                tenant = (
                    await session.execute(select(Tenant).where(Tenant.id == identity.tenant_id))
                ).scalar_one_or_none()
    if tenant is None:
        verify_password(DUMMY_PASSWORD_HASH, body.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    user: User | None = None
    async with tenant_session(session_factory, tenant.id) as session:
        user = (
            await session.execute(select(User).where(User.email == normalized_email))
        ).scalar_one_or_none()
        if user is None or not user.is_active:
            verify_password(DUMMY_PASSWORD_HASH, body.password)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials",
            )
        if not verify_password(user.password_hash, body.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials",
            )

        user.last_login_at = datetime.now(UTC)
        session.add(
            AuditLog(
                tenant_id=tenant.id,
                actor_user_id=user.id,
                action="auth.login",
                resource_type="user",
                resource_id=user.id,
                details_json={"ip": client_ip},
            )
        )

    ctx = AuthContext(
        user_id=user.id,
        tenant_id=user.tenant_id,
        role=user.role,  # type: ignore[arg-type]
        email=user.email,
        token_version=user.token_version,
    )
    token = create_access_token(ctx, settings)
    csrf_token = secrets.token_urlsafe(24)
    _set_auth_cookies(response, token, csrf_token, settings)
    return MeResponse(
        user_id=str(ctx.user_id),
        tenant_id=str(ctx.tenant_id),
        email=ctx.email,
        role=ctx.role,
    )


def _build_workspace_slug(email: str, name: str) -> str:
    seed_part = name or email.split("@", 1)[0]
    cleaned = _SLUG_SAFE_RE.sub("-", seed_part.lower()).strip("-")[:48] or "workspace"
    return f"{cleaned}-{secrets.token_hex(3)}"


@router.post("/neon-exchange", response_model=MeResponse)
async def neon_exchange(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    body: NeonExchangeRequest | None = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MeResponse:
    """Verify a Neon Auth JWKS JWT and issue OpsBridge HttpOnly JWT + CSRF RLS cookies."""
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin header rejected by CSRF policy",
        )

    raw_token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization[7:].strip()
    elif body is not None and body.token:
        raw_token = body.token.strip()
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Neon Auth bearer token required",
        )

    claims = await verify_neon_auth_jwt(raw_token, settings)
    sub = str(claims["sub"]).strip()
    email = str(claims["email"]).strip().lower()
    email_verified = bool(claims.get("emailVerified", False))
    display_name = str(claims.get("name") or email.split("@", 1)[0]).strip()

    client_ip = request.client.host if request.client else "unknown"
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        rl = await check_rate_limit(
            redis_client,
            f"neon_exchange:{client_ip}:{email}",
            settings.login_rate_limit_max_attempts,
            window_seconds=settings.login_rate_limit_window_seconds,
        )
        if not rl.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many authentication attempts; retry later",
                headers={"Retry-After": str(rl.retry_after_seconds)},
            )

    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        identity = (
            await session.execute(
                select(AuthIdentity).where(AuthIdentity.neon_auth_sub == sub)
            )
        ).scalar_one_or_none()
        if identity is None:
            identity = (
                await session.execute(select(AuthIdentity).where(AuthIdentity.email == email))
            ).scalar_one_or_none()
            if identity is not None and not email_verified:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Verify your email address before linking an existing workspace",
                )

    now = datetime.now(UTC)
    target_user_id: UUID
    target_tenant_id: UUID
    target_role: str
    target_tv: int

    if identity is not None:
        target_tenant_id = identity.tenant_id
        target_user_id = identity.user_id
        async with tenant_session(session_factory, target_tenant_id) as session:
            user = (
                await session.execute(select(User).where(User.id == target_user_id))
            ).scalar_one_or_none()
            if user is None or not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User account is disabled",
                )
            linked = False
            if identity.neon_auth_sub is None:
                await session.execute(
                    update(AuthIdentity)
                    .where(AuthIdentity.id == identity.id)
                    .values(neon_auth_sub=sub)
                )
                linked = True
            user.last_login_at = now
            session.add(
                AuditLog(
                    tenant_id=target_tenant_id,
                    actor_user_id=user.id,
                    action="auth.neon_linked" if linked else "auth.neon_login",
                    resource_type="user",
                    resource_id=user.id,
                    details_json={"ip": client_ip, "email_verified": email_verified},
                )
            )
            target_role = user.role
            target_tv = user.token_version
    else:
        slug = _build_workspace_slug(email, display_name)
        async with session_factory() as session, session.begin():
            new_tenant = Tenant(
                slug=slug,
                name=f"{display_name[:120]} Workspace",
                plan="free",
            )
            session.add(new_tenant)
            await session.flush()

            await set_tenant_context(session, new_tenant.id)
            new_user = User(
                tenant_id=new_tenant.id,
                email=email,
                password_hash="!neon_auth_managed!",
                role="admin",
                is_active=True,
                token_version=1,
                last_login_at=now,
            )
            session.add(new_user)
            await session.flush()

            for provider in ("github", "stripe", "slack"):
                raw_secret = f"whsec_{secrets.token_hex(16)}"
                session.add(
                    IntegrationSecret(
                        tenant_id=new_tenant.id,
                        provider=provider,
                        secret_enc=encrypt_secret(raw_secret, settings.secret_encryption_key),
                        secret_hint=mask_secret(raw_secret),
                    )
                )

            session.add(
                AuthIdentity(
                    neon_auth_sub=sub,
                    email=email,
                    tenant_id=new_tenant.id,
                    user_id=new_user.id,
                )
            )
            session.add(
                AuditLog(
                    tenant_id=new_tenant.id,
                    actor_user_id=new_user.id,
                    action="auth.workspace_provisioned",
                    resource_type="tenant",
                    resource_id=new_tenant.id,
                    details_json={"slug": slug, "ip": client_ip},
                )
            )
            target_tenant_id = new_tenant.id
            target_user_id = new_user.id
            target_role = "admin"
            target_tv = 1

    ctx = AuthContext(
        user_id=target_user_id,
        tenant_id=target_tenant_id,
        role=target_role,  # type: ignore[arg-type]
        email=email,
        token_version=target_tv,
    )
    _set_auth_cookies(
        response,
        create_access_token(ctx, settings),
        secrets.token_urlsafe(24),
        settings,
    )
    return MeResponse(
        user_id=str(ctx.user_id),
        tenant_id=str(ctx.tenant_id),
        email=ctx.email,
        role=ctx.role,
    )


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    session_cookie: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin header rejected by CSRF policy",
        )

    token = session_cookie
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token:
        try:
            ctx, exp = decode_access_token(token, settings)
            await revoke_jti(getattr(request.app.state, "redis", None), ctx.jti, exp)
        except HTTPException:
            pass

    response.delete_cookie(SESSION_COOKIE_NAME)
    response.delete_cookie(CSRF_COOKIE_NAME)
    return {"status": "logged_out"}


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    ctx: Annotated[AuthContext, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """Rotate user password, bump token_version to revoke old sessions, and refresh cookie."""
    new_tv = ctx.token_version + 1
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        user = (
            await session.execute(select(User).where(User.id == ctx.user_id))
        ).scalar_one_or_none()
        if user is None or not verify_password(user.password_hash, body.current_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect",
            )
        new_tv = user.token_version + 1
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(password_hash=hash_password(body.new_password), token_version=new_tv)
        )
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="auth.password_changed",
                resource_type="user",
                resource_id=ctx.user_id,
                details_json={},
            )
        )

    await revoke_jti(
        getattr(request.app.state, "redis", None),
        ctx.jti,
        int(datetime.now(UTC).timestamp()) + settings.jwt_expire_minutes * 60,
    )
    refreshed_ctx = AuthContext(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        role=ctx.role,
        email=ctx.email,
        token_version=new_tv,
    )
    _set_auth_cookies(
        response,
        create_access_token(refreshed_ctx, settings),
        secrets.token_urlsafe(24),
        settings,
    )
    return {"status": "password_updated"}


@router.get("/me", response_model=MeResponse)
async def me(
    response: Response,
    ctx: Annotated[AuthContext, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
    csrf_cookie: Annotated[str | None, Cookie(alias=CSRF_COOKIE_NAME)] = None,
) -> MeResponse:
    if not csrf_cookie:
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=secrets.token_urlsafe(24),
            httponly=False,
            secure=settings.cookie_secure,
            samesite="lax",
            max_age=settings.jwt_expire_minutes * 60,
        )
    return MeResponse(
        user_id=str(ctx.user_id),
        tenant_id=str(ctx.tenant_id),
        email=ctx.email,
        role=ctx.role,
    )
