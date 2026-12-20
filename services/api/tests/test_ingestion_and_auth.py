"""Unit tests for header redaction, JWT auth/RBAC enforcement, body limits, and /health."""

from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE_NAME, AuthContext, create_access_token, require_role
from app.main import create_app
from app.services.ingestion import redact_headers
from opsbridge_shared.config import get_settings


def test_redact_headers_strips_sensitive_values() -> None:
    cleaned = redact_headers(
        {
            "Authorization": "Bearer supersecret",
            "Cookie": "session=xyz",
            "X-API-Key": "sk-live-123",
            "X-GitHub-Delivery": "delivery-abc",
        }
    )
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["cookie"] == "[REDACTED]"
    assert cleaned["x-api-key"] == "[REDACTED]"
    assert cleaned["x-github-delivery"] == "delivery-abc"


def test_health_endpoint_ok() -> None:
    app = create_app()
    client = TestClient(app, raise_server_exceptions=True)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_auth_me_requires_token_and_decodes_bearer_or_cookie() -> None:
    app = create_app()
    client = TestClient(app)

    unauth = client.get("/api/v1/auth/me")
    assert unauth.status_code == 401

    settings = get_settings()
    token = create_access_token(
        AuthContext(
            user_id=uuid4(),
            tenant_id=uuid4(),
            role="engineer",
            email="eng@acme.example",
        ),
        settings,
    )
    via_header = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert via_header.status_code == 200
    assert via_header.json()["role"] == "engineer"

    client.cookies.set(SESSION_COOKIE_NAME, token)
    via_cookie = client.get("/api/v1/auth/me")
    assert via_cookie.status_code == 200
    assert via_cookie.json()["email"] == "eng@acme.example"

    logged_out = client.post("/api/v1/auth/logout")
    assert logged_out.status_code == 200


def test_oversized_webhook_rejected_before_parsing() -> None:
    app = create_app()
    client = TestClient(app)
    oversized = b"x" * (get_settings().webhook_max_body_bytes + 10)
    resp = client.post("/webhooks/github/acme-prod", content=oversized)
    assert resp.status_code == 413


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("admin", 200),
        ("engineer", 200),
        ("viewer", 403),
    ],
)
def test_rbac_dependency_enforces_roles(role: str, expected_status: int) -> None:
    settings = get_settings()
    test_app = FastAPI()

    @test_app.post("/protected")
    async def protected(
        ctx: AuthContext = Depends(require_role("admin", "engineer")),
    ) -> dict[str, str]:
        return {"role": ctx.role}

    token = create_access_token(
        AuthContext(
            user_id=uuid4(),
            tenant_id=uuid4(),
            role=role,  # type: ignore[arg-type]
            email=f"{role}@acme.example",
        ),
        settings,
    )
    client = TestClient(test_app)
    resp = client.post("/protected", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == expected_status


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("admin", 200),
        ("engineer", 403),
        ("viewer", 403),
    ],
)
def test_admin_only_rbac_blocks_engineer_and_viewer(role: str, expected_status: int) -> None:
    settings = get_settings()
    test_app = FastAPI()

    @test_app.post("/rotate-secret")
    async def rotate(ctx: AuthContext = Depends(require_role("admin"))) -> dict[str, str]:
        return {"role": ctx.role}

    token = create_access_token(
        AuthContext(
            user_id=uuid4(),
            tenant_id=uuid4(),
            role=role,  # type: ignore[arg-type]
            email=f"{role}@acme.example",
        ),
        settings,
    )
    client = TestClient(test_app)
    resp = client.post("/rotate-secret", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == expected_status
