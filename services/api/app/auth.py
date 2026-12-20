"""JWT authentication, token revocation, CSRF guard, and RBAC FastAPI dependencies."""

import hmac
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy import select

from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.logging import get_logger
from opsbridge_shared.models import User
from opsbridge_shared.schemas import RoleName

logger = get_logger(__name__)

ph = PasswordHasher()
DUMMY_PASSWORD_HASH = ph.hash("opsbridge-timing-normalization-placeholder")

SESSION_COOKIE_NAME = "opsbridge_session"
CSRF_COOKIE_NAME = "opsbridge_csrf"
JWT_ISSUER = "opsbridge"
JWT_AUDIENCE = "opsbridge-console"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True, slots=True)
class AuthContext:
    user_id: UUID
    tenant_id: UUID
    role: RoleName
    email: str
    jti: str = ""
    token_version: int = 1


def hash_password(plaintext: str) -> str:
    return ph.hash(plaintext)


def verify_password(password_hash: str, plaintext: str) -> bool:
    try:
        return ph.verify(password_hash, plaintext)
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False


_JWKS_CACHE: dict[str, tuple[float, jwt.PyJWKSet]] = {}
_JWKS_TTL_SECONDS = 300.0


def _resolve_neon_auth_endpoints(settings: Settings) -> tuple[str, str]:
    base_url = settings.neon_auth_base_url.strip().rstrip("/")
    if not base_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Neon Auth is not configured on this backend",
        )
    parts = urlsplit(base_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    jwks_url = settings.neon_auth_jwks_url.strip() or f"{base_url}/.well-known/jwks.json"
    return origin, jwks_url


async def _fetch_jwks(jwks_url: str, *, force_refresh: bool = False) -> jwt.PyJWKSet:
    now = time.monotonic()
    cached = _JWKS_CACHE.get(jwks_url)
    if not force_refresh and cached is not None and (now - cached[0]) < _JWKS_TTL_SECONDS:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(jwks_url)
            resp.raise_for_status()
            jwk_set = jwt.PyJWKSet.from_dict(resp.json())
    except Exception as exc:
        logger.warning("neon_auth_jwks_fetch_failed", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to fetch Neon Auth signing keys",
        ) from exc
    _JWKS_CACHE[jwks_url] = (now, jwk_set)
    return jwk_set


async def verify_neon_auth_jwt(token: str, settings: Settings) -> dict[str, Any]:
    """Verify a Neon Auth (Managed Better Auth) EdDSA JWT against the branch JWKS."""
    origin, jwks_url = _resolve_neon_auth_endpoints(settings)
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed Neon Auth token",
        ) from exc

    kid = header.get("kid")
    jwk_set = await _fetch_jwks(jwks_url)
    signing_key = next((k for k in jwk_set.keys if k.key_id == kid), None) if kid else None
    if signing_key is None and kid:
        jwk_set = await _fetch_jwks(jwks_url, force_refresh=True)
        signing_key = next((k for k in jwk_set.keys if k.key_id == kid), None)
    if signing_key is None and not kid and len(jwk_set.keys) == 1:
        signing_key = jwk_set.keys[0]
    if signing_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown Neon Auth signing key",
        )

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            key=signing_key.key,
            algorithms=["EdDSA"],
            issuer=origin,
            audience=origin,
            options={"require": ["sub", "email", "exp", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Neon Auth token",
        ) from exc

    if payload.get("banned") is True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is banned",
        )
    return payload


def create_access_token(ctx: AuthContext, settings: Settings) -> str:
    now = datetime.now(UTC)
    jti = ctx.jti or str(uuid4())
    payload = {
        "sub": str(ctx.user_id),
        "tid": str(ctx.tenant_id),
        "role": ctx.role,
        "email": ctx.email,
        "jti": jti,
        "tv": ctx.token_version,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> tuple[AuthContext, int]:
    """Decode & validate JWT, returning (AuthContext, exp_timestamp)."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["sub", "tid", "role", "email", "jti", "tv", "iss", "aud", "exp"]},
        )
        ctx = AuthContext(
            user_id=UUID(payload["sub"]),
            tenant_id=UUID(payload["tid"]),
            role=payload["role"],
            email=payload["email"],
            jti=str(payload["jti"]),
            token_version=int(payload["tv"]),
        )
        return ctx, int(payload["exp"])
    except (jwt.PyJWTError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token",
        ) from exc


async def revoke_jti(redis_client: Redis | None, jti: str, exp_timestamp: int) -> None:
    """Persist a logged-out JWT ID in Redis until its natural expiry."""
    if redis_client is None or not jti:
        return
    ttl = max(1, exp_timestamp - int(datetime.now(UTC).timestamp()))
    try:
        await redis_client.setex(f"opsbridge:revoked_jti:{jti}", ttl, "1")
    except Exception as exc:
        logger.warning("jwt_revocation_redis_error", error=str(exc))


async def is_jti_revoked(redis_client: Redis | None, jti: str) -> bool:
    if redis_client is None or not jti:
        return False
    try:
        return bool(await redis_client.exists(f"opsbridge:revoked_jti:{jti}"))
    except Exception as exc:
        logger.warning("jwt_revocation_check_failed", error=str(exc))
        return False


def _enforce_csrf(
    *,
    request: Request,
    settings: Settings,
    csrf_cookie: str | None,
    csrf_header: str | None,
) -> None:
    if not settings.csrf_enabled or request.method.upper() not in _MUTATING_METHODS:
        return

    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin header rejected by CSRF policy",
        )

    if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF token missing or invalid",
        )


async def get_current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session_cookie: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
    csrf_cookie: Annotated[str | None, Cookie(alias=CSRF_COOKIE_NAME)] = None,
    authorization: Annotated[str | None, Header()] = None,
    x_csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthContext:
    token: str | None = None
    auth_scheme: str | None = None

    if session_cookie:
        token = session_cookie
        auth_scheme = "cookie"
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        auth_scheme = "bearer"

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    ctx, _ = decode_access_token(token, settings)

    if auth_scheme == "cookie":
        _enforce_csrf(
            request=request,
            settings=settings,
            csrf_cookie=csrf_cookie,
            csrf_header=x_csrf_token,
        )

    redis_client: Redis | None = getattr(request.app.state, "redis", None)
    if await is_jti_revoked(redis_client, ctx.jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session token has been revoked",
        )

    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        async with tenant_session(session_factory, ctx.tenant_id) as session:
            user = (
                await session.execute(select(User).where(User.id == ctx.user_id))
            ).scalar_one_or_none()
            if user is None or not user.is_active or user.token_version != ctx.token_version:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User session invalidated or account disabled",
                )
            ctx = AuthContext(
                user_id=user.id,
                tenant_id=user.tenant_id,
                role=user.role,  # type: ignore[arg-type]
                email=user.email,
                jti=ctx.jti,
                token_version=user.token_version,
            )

    return ctx


def require_role(*allowed_roles: RoleName):  # type: ignore[no-untyped-def]
    """Build a FastAPI dependency enforcing tenant RBAC strictly on the server."""

    async def _checker(
        ctx: Annotated[AuthContext, Depends(get_current_user)],
    ) -> AuthContext:
        if ctx.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{ctx.role}' does not have permission for this action",
            )
        return ctx

    return _checker
