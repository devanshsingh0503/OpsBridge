"""Unit tests for Neon Auth EdDSA JWKS verification, session exchange, and email-only login."""

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from app.auth import _JWKS_CACHE, CSRF_COOKIE_NAME, SESSION_COOKIE_NAME, verify_password
from app.main import create_app
from opsbridge_shared.config import Settings, get_settings


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_eddsa_keypair(kid: str = "test-kid-1") -> tuple[Ed25519PrivateKey, dict[str, Any]]:
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    jwks = {
        "keys": [
            {
                "alg": "EdDSA",
                "crv": "Ed25519",
                "kty": "OKP",
                "x": _b64url(pub_raw),
                "kid": kid,
            }
        ]
    }
    return priv, jwks


def _sign_neon_jwt(
    priv: Ed25519PrivateKey,
    *,
    kid: str = "test-kid-1",
    sub: str = "neon-sub-1",
    email: str = "dev@example.com",
    email_verified: bool = True,
    banned: bool = False,
    issuer: str = "https://ep-test.neonauth.aws.neon.tech",
    audience: str = "https://ep-test.neonauth.aws.neon.tech",
    exp_delta: timedelta = timedelta(minutes=10),
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": sub,
        "email": email,
        "emailVerified": email_verified,
        "name": "Dev User",
        "banned": banned,
        "iat": int(now.timestamp()),
        "exp": int((now + exp_delta).timestamp()),
        "iss": issuer,
        "aud": audience,
    }
    return jwt.encode(payload, priv, algorithm="EdDSA", headers={"kid": kid})


def test_verify_password_handles_neon_managed_placeholder() -> None:
    assert verify_password("!neon_auth_managed!", "any-password") is False


def test_neon_exchange_rejects_unverified_link_and_provisions_workspace() -> None:
    _JWKS_CACHE.clear()
    priv, jwks = _make_eddsa_keypair()
    neon_base = "https://ep-test.neonauth.aws.neon.tech/neondb/auth"
    test_settings = Settings(
        neon_auth_base_url=neon_base,
        cors_origins=["https://opsbridge.example"],
    )

    unverified_existing_jwt = _sign_neon_jwt(
        priv, sub="sub-unverified", email="admin@acme-prod.example", email_verified=False
    )
    new_user_jwt = _sign_neon_jwt(
        priv, sub="sub-new", email="newfounder@startup.io", email_verified=False
    )
    banned_jwt = _sign_neon_jwt(priv, sub="sub-banned", banned=True)

    existing_identity = SimpleNamespace(
        id=uuid4(),
        neon_auth_sub=None,
        email="admin@acme-prod.example",
        tenant_id=uuid4(),
        user_id=uuid4(),
    )

    class _FakeScalarResult:
        def __init__(self, val: Any) -> None:
            self._val = val

        def scalar_one_or_none(self) -> Any:
            return self._val

    class _FakeSession:
        def __init__(self, results: list[Any]) -> None:
            self._results = list(results)
            self.added: list[Any] = []

        async def __aenter__(self) -> "_FakeSession":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def begin(self) -> "_FakeSession":
            return self

        async def execute(self, _stmt: Any, _params: Any = None) -> _FakeScalarResult:
            val = self._results.pop(0) if self._results else None
            return _FakeScalarResult(val)

        def add(self, obj: Any) -> None:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()
            self.added.append(obj)

        async def flush(self) -> None:
            return None

    created_sessions: list[_FakeSession] = []

    def _session_factory_for(results: list[Any]) -> Any:
        def _factory() -> _FakeSession:
            s = _FakeSession(results)
            created_sessions.append(s)
            return s

        return _factory

    @asynccontextmanager
    async def _noop_set_tenant(_sess: Any, _tid: Any) -> AsyncIterator[None]:
        yield

    with (
        patch("app.auth._fetch_jwks", AsyncMock(return_value=jwt.PyJWKSet.from_dict(jwks))),
        patch("app.api.v1.auth.set_tenant_context", AsyncMock()),
    ):
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: test_settings
        app.state.redis = None
        client = TestClient(app)

        # 1. Banned user rejected 403.
        res_banned = client.post(
            "/api/v1/auth/neon-exchange",
            headers={"Authorization": f"Bearer {banned_jwt}"},
        )
        assert res_banned.status_code == 403

        # 2. Unverified email cannot hijack existing identity.
        app.state.session_factory = _session_factory_for([None, existing_identity])
        res_unverified = client.post(
            "/api/v1/auth/neon-exchange",
            headers={"Authorization": f"Bearer {unverified_existing_jwt}"},
        )
        assert res_unverified.status_code == 403

        # 3. Brand-new user gets an isolated workspace, admin user, 3 webhook secrets, and cookies.
        created_sessions.clear()
        app.state.session_factory = _session_factory_for([None, None])
        res_new = client.post(
            "/api/v1/auth/neon-exchange",
            headers={
                "Authorization": f"Bearer {new_user_jwt}",
                "Origin": "https://opsbridge.example",
            },
        )
        assert res_new.status_code == 200
        body = res_new.json()
        assert body["email"] == "newfounder@startup.io"
        assert body["role"] == "admin"
        assert SESSION_COOKIE_NAME in res_new.cookies
        assert CSRF_COOKIE_NAME in res_new.cookies
        # Added: Tenant, User, 3 IntegrationSecrets, AuthIdentity, AuditLog = 7 ORM rows.
        assert len(created_sessions[-1].added) == 7
