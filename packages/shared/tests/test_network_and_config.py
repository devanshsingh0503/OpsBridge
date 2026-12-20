"""Unit tests for outbound URL SSRF guards and strict embedding provider config."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from opsbridge_shared.config import Settings
from opsbridge_shared.network import is_safe_outbound_https_url
from opsbridge_shared.rag import (
    GeminiEmbeddingProvider,
    LocalHashEmbeddingProvider,
    build_embedding_provider,
    compute_content_hash,
    upsert_runbook,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://hooks.slack.com/services/T000/B000/XXXX", True),
        ("http://hooks.slack.com/services/T000/B000/XXXX", False),
        ("https://localhost/hook", False),
        ("https://127.0.0.1/hook", False),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://10.0.0.5/webhook", False),
        ("https://service.internal/webhook", False),
        ("not-a-url", False),
    ],
)
def test_ssrf_url_guard(url: str, expected: bool) -> None:
    assert is_safe_outbound_https_url(url) is expected


def test_build_embedding_provider_fails_fast_in_production() -> None:
    prod_settings = Settings(environment="production", llm_provider="gemini", gemini_api_key="")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        build_embedding_provider(prod_settings)

    dev_settings = Settings(environment="development", llm_provider="gemini", gemini_api_key="")
    assert isinstance(build_embedding_provider(dev_settings), LocalHashEmbeddingProvider)

    with_key = Settings(environment="production", llm_provider="gemini", gemini_api_key="test-key")
    assert isinstance(build_embedding_provider(with_key), GeminiEmbeddingProvider)


def test_runtime_security_validation_rejects_dev_defaults_in_prod() -> None:
    valid_fernet = Fernet.generate_key().decode("utf-8")
    base_prod: dict[str, Any] = {
        "environment": "production",
        "secret_encryption_key": valid_fernet,
        "jwt_secret": "x" * 48,
        "cookie_secure": True,
        "cors_origins": ["https://ops.example.com"],
        "database_url": "postgresql+asyncpg://opsbridge:strongpw@db:5432/opsbridge",
        "metrics_auth_token": "metrics-secret-token-1234",
    }
    Settings(**base_prod).validate_runtime_security()

    with pytest.raises(RuntimeError, match="SECRET_ENCRYPTION_KEY"):
        Settings(
            **{**base_prod, "secret_encryption_key": "A" * 43 + "="}
        ).validate_runtime_security()

    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        Settings(**{**base_prod, "jwt_secret": "short"}).validate_runtime_security()

    with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
        Settings(**{**base_prod, "cookie_secure": False}).validate_runtime_security()

    with pytest.raises(RuntimeError, match="METRICS_AUTH_TOKEN"):
        Settings(**{**base_prod, "metrics_auth_token": ""}).validate_runtime_security()


@pytest.mark.parametrize(
    ("raw_cors", "expected"),
    [
        ("", ["http://localhost:3000"]),
        ("https://opsbridge.vercel.app/", ["https://opsbridge.vercel.app"]),
        (
            "https://a.vercel.app/, https://b.vercel.app",
            ["https://a.vercel.app", "https://b.vercel.app"],
        ),
        ('["https://opsbridge.vercel.app/"]', ["https://opsbridge.vercel.app"]),
        ("['https://opsbridge.vercel.app']", ["https://opsbridge.vercel.app"]),
    ],
)
def test_cors_origins_env_parsing_handles_plain_and_json(
    monkeypatch: pytest.MonkeyPatch, raw_cors: str, expected: list[str]
) -> None:
    monkeypatch.setenv("CORS_ORIGINS", raw_cors)
    settings = Settings(_env_file=None)
    assert settings.cors_origins == expected


async def test_upsert_runbook_reembeds_when_embedding_model_changes() -> None:
    md = "# Postgres Guide\n\n## Mitigation\nCheck pg_stat_activity\n"
    existing = SimpleNamespace(
        id=uuid4(),
        content_hash=compute_content_hash(md),
        embedding_model="local-hash-1536",
        source_path="old.md",
    )

    class FakeExecResult:
        def __init__(self, obj: Any) -> None:
            self._obj = obj

        def scalar_one_or_none(self) -> Any:
            return self._obj

    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[FakeExecResult(existing), FakeExecResult(None)]
    )
    session.add = lambda _obj: None

    embedder = LocalHashEmbeddingProvider()
    embedder.model_name = "text-embedding-3-small"

    _rb, chunks_written, updated = await upsert_runbook(
        session,
        tenant_id=uuid4(),
        markdown_text=md,
        embedder=embedder,
    )
    assert updated is True
    assert chunks_written == 1
    assert existing.embedding_model == "text-embedding-3-small"
