"""Unit tests for dual-key rotation, CSRF, JWT revocation, /metrics auth, and admin APIs."""

import hashlib
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.v1.dlq import router as dlq_router
from app.api.v1.settings import router as settings_router
from app.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    AuthContext,
    create_access_token,
    get_current_user,
    require_role,
)
from app.main import create_app
from app.services.hmac_verify import SignatureVerificationError, verify_webhook_signature_any
from app.services.ingestion import (
    extract_github_deployment,
    redact_headers,
    scrub_sensitive_payload,
)
from app.services.rate_limit import RateLimitResult
from opsbridge_shared.config import Settings, get_settings


def test_dual_key_webhook_verification_supports_rotation_overlap() -> None:
    raw = b'{"action":"opened","number":7}'
    old_secret = "whsec_old_secret_1"
    new_secret = "whsec_new_secret_2"
    sig_old = "sha256=" + hmac.new(old_secret.encode(), raw, hashlib.sha256).hexdigest()
    sig_new = "sha256=" + hmac.new(new_secret.encode(), raw, hashlib.sha256).hexdigest()

    # Both newest and prior grace-window secret validate cleanly.
    verify_webhook_signature_any(
        provider="github",
        raw_body=raw,
        secrets=[new_secret, old_secret],
        github_signature=sig_old,
    )
    verify_webhook_signature_any(
        provider="github",
        raw_body=raw,
        secrets=[new_secret, old_secret],
        github_signature=sig_new,
    )

    try:
        verify_webhook_signature_any(
            provider="github",
            raw_body=raw,
            secrets=[new_secret, old_secret],
            github_signature="sha256=deadbeef",
        )
    except SignatureVerificationError as exc:
        assert exc.reason == "signature_mismatch"
    else:
        raise AssertionError("Expected SignatureVerificationError")


def test_redact_headers_and_scrub_payload() -> None:
    cleaned = redact_headers(
        {
            "X-Hub-Signature-256": "sha256=abc",
            "Stripe-Signature": "t=1,v1=xyz",
            "X-Forwarded-For": "203.0.113.9",
            "X-GitHub-Event": "issues",
        }
    )
    assert cleaned["x-hub-signature-256"] == "[REDACTED]"
    assert cleaned["stripe-signature"] == "[REDACTED]"
    assert cleaned["x-forwarded-for"] == "[REDACTED]"
    assert cleaned["x-github-event"] == "issues"

    scrubbed = scrub_sensitive_payload(
        {
            "issue": {"title": "Leaked token credential exposed in public commit"},
            "nested": {"api_key": "sk-live-secret", "password": "pw", "safe": "ok"},
        }
    )
    assert scrubbed["issue"]["title"] == "Leaked token credential exposed in public commit"
    assert scrubbed["nested"]["api_key"] == "[REDACTED]"
    assert scrubbed["nested"]["password"] == "[REDACTED]"
    assert scrubbed["nested"]["safe"] == "ok"


def test_cookie_auth_requires_csrf_on_mutations_and_checks_jti_revocation() -> None:
    settings = get_settings()
    app = FastAPI()

    @app.post("/mutate")
    async def mutate(
        ctx: AuthContext = Depends(require_role("admin", "engineer")),
    ) -> dict[str, str]:
        return {"email": ctx.email}

    token = create_access_token(
        AuthContext(
            user_id=uuid4(),
            tenant_id=uuid4(),
            role="engineer",
            email="eng@acme.example",
            jti="jti-123",
            token_version=1,
        ),
        settings,
    )

    redis_mock = AsyncMock()
    redis_mock.exists = AsyncMock(return_value=0)
    app.state.redis = redis_mock

    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    client.cookies.set(CSRF_COOKIE_NAME, "csrf-abc")

    # Missing X-CSRF-Token header -> blocked with 403.
    no_csrf = client.post("/mutate")
    assert no_csrf.status_code == 403

    # Wrong Origin -> blocked with 403.
    bad_origin = client.post(
        "/mutate",
        headers={"X-CSRF-Token": "csrf-abc", "Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403

    # Valid double-submit CSRF -> 200.
    ok_resp = client.post("/mutate", headers={"X-CSRF-Token": "csrf-abc"})
    assert ok_resp.status_code == 200

    # Revoked jti in Redis -> 401.
    redis_mock.exists = AsyncMock(return_value=1)
    revoked_resp = client.post("/mutate", headers={"X-CSRF-Token": "csrf-abc"})
    assert revoked_resp.status_code == 401


def test_db_user_revocation_and_disabled_account_rejected() -> None:
    settings = get_settings()
    user_id = uuid4()
    tenant_id = uuid4()

    app = FastAPI()

    @app.get("/check")
    async def check(ctx: AuthContext = Depends(get_current_user)) -> dict[str, str]:
        return {"role": ctx.role}

    db_user = SimpleNamespace(
        id=user_id,
        tenant_id=tenant_id,
        role="admin",
        email="admin@acme.example",
        is_active=True,
        token_version=2,
    )

    class FakeResult:
        def scalar_one_or_none(self) -> Any:
            return db_user

    class FakeSession:
        async def execute(self, _stmt: Any) -> FakeResult:
            return FakeResult()

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    app.state.session_factory = object()

    stale_token = create_access_token(
        AuthContext(
            user_id=user_id,
            tenant_id=tenant_id,
            role="admin",
            email="admin@acme.example",
            token_version=1,
        ),
        settings,
    )
    valid_token = create_access_token(
        AuthContext(
            user_id=user_id,
            tenant_id=tenant_id,
            role="admin",
            email="admin@acme.example",
            token_version=2,
        ),
        settings,
    )

    with patch("app.auth.tenant_session", fake_tenant_session):
        client = TestClient(app)
        stale_res = client.get("/check", headers={"Authorization": f"Bearer {stale_token}"})
        assert stale_res.status_code == 401
        valid_res = client.get("/check", headers={"Authorization": f"Bearer {valid_token}"})
        assert valid_res.status_code == 200

        db_user.is_active = False
        disabled_res = client.get("/check", headers={"Authorization": f"Bearer {valid_token}"})
        assert disabled_res.status_code == 401


def test_metrics_requires_bearer_token_when_configured() -> None:
    with patch(
        "app.main.get_settings",
        return_value=Settings(metrics_auth_token="metrics-secret-12345"),
    ):
        app = create_app()
        client = TestClient(app)
        assert client.get("/metrics").status_code == 401
        assert (
            client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        )
        ok = client.get(
            "/metrics", headers={"Authorization": "Bearer metrics-secret-12345"}
        )
        assert ok.status_code == 200


def test_login_rate_limited_returns_429() -> None:
    app = create_app()
    app.state.redis = AsyncMock()
    app.state.session_factory = AsyncMock()

    with patch(
        "app.api.v1.auth.check_rate_limit",
        AsyncMock(return_value=RateLimitResult(allowed=False, remaining=0, retry_after_seconds=60)),
    ):
        resp = TestClient(app).post(
            "/api/v1/auth/login",
            json={"tenant_slug": "acme", "email": "a@acme.example", "password": "secret"},
        )
    assert resp.status_code == 429
    assert resp.headers["retry-after"] == "60"


def test_admin_cannot_demote_self_and_dlq_discard() -> None:
    admin_id = uuid4()
    tenant_id = uuid4()
    dlq_id = uuid4()
    webhook_id = uuid4()

    app = FastAPI()
    app.include_router(settings_router)
    app.include_router(dlq_router)
    app.dependency_overrides[get_current_user] = lambda: AuthContext(
        user_id=admin_id,
        tenant_id=tenant_id,
        role="admin",
        email="admin@acme.example",
    )

    added: list[Any] = []
    dlq_row = SimpleNamespace(id=dlq_id, webhook_id=webhook_id)

    class FakeResult:
        def __init__(self, obj: Any) -> None:
            self._obj = obj

        def scalar_one_or_none(self) -> Any:
            return self._obj

    class FakeSession:
        async def execute(self, _stmt: Any) -> FakeResult:
            return FakeResult(dlq_row)

        def add(self, obj: Any) -> None:
            added.append(obj)

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    app.state.session_factory = object()
    client = TestClient(app)

    self_demote = client.patch(f"/api/v1/settings/users/{admin_id}", json={"role": "viewer"})
    assert self_demote.status_code == 400

    with patch("app.api.v1.dlq.tenant_session", fake_tenant_session):
        discard = client.post(f"/api/v1/dlq/{dlq_id}/discard")
    assert discard.status_code == 200
    assert discard.json()["status"] == "discarded"
    assert any(getattr(o, "action", None) == "dlq.discard" for o in added)


def test_extract_github_deployment_and_record_endpoint() -> None:
    tid = uuid4()
    dep = extract_github_deployment(
        tenant_id=tid,
        event_type="deployment_status",
        payload={
            "repository": {"name": "checkout-api"},
            "sender": {"login": "octocat"},
            "deployment": {"environment": "production", "sha": "abc12345"},
            "deployment_status": {"state": "failure"},
        },
    )
    assert dep is not None
    assert dep.service == "checkout-api"
    assert dep.status == "failed"
    assert dep.commit_sha == "abc12345"

    app = FastAPI()
    app.include_router(settings_router)
    app.dependency_overrides[get_current_user] = lambda: AuthContext(
        user_id=uuid4(),
        tenant_id=tid,
        role="engineer",
        email="eng@acme.example",
    )

    added: list[Any] = []

    class FakeSession:
        async def flush(self) -> None:
            for obj in added:
                if getattr(obj, "id", None) is None:
                    obj.id = uuid4()
                if getattr(obj, "deployed_at", None) is None:
                    from datetime import UTC, datetime

                    obj.deployed_at = datetime.now(UTC)

        def add(self, obj: Any) -> None:
            added.append(obj)

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    app.state.session_factory = object()
    with patch("app.api.v1.settings.tenant_session", fake_tenant_session):
        resp = TestClient(app).post(
            "/api/v1/settings/deployments",
            json={
                "service": "worker",
                "environment": "production",
                "commit_sha": "deadbeef1234",
                "status": "succeeded",
            },
        )
    assert resp.status_code == 201
    assert resp.json()["service"] == "worker"
    assert any(getattr(o, "action", None) == "deployment.recorded" for o in added)
