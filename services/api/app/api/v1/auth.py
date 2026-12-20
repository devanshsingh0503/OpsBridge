"""Authentication routes issuing HttpOnly JWT + double-submit CSRF cookies."""

import secrets
from datetime import UTC, datetime
from typing import Annotated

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
    verify_password,
)
from app.services.rate_limit import check_rate_limit
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.models import AuditLog, Tenant, User

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    tenant_slug: str = Field(min_length=1, max_length=64)
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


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
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        rl_key = f"login:{client_ip}:{body.tenant_slug}:{body.email.lower()}"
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
    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == body.tenant_slug))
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
            await session.execute(select(User).where(User.email == body.email.lower()))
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
