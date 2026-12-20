"""Environment-driven settings using pydantic-settings."""

import json
from functools import lru_cache
from typing import Annotated, Any, Literal

from cryptography.fernet import Fernet
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_INSECURE_DEFAULT_FERNET_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
_INSECURE_DEFAULT_JWT_PREFIX = "change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime
    environment: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    # PostgreSQL (separate migration role vs non-superuser RLS runtime role)
    database_admin_url: str = (
        "postgresql+asyncpg://postgres:postgres@localhost:5432/opsbridge"
    )
    database_url: str = (
        "postgresql+asyncpg://opsbridge_app:opsbridge_app_dev@localhost:5432/opsbridge"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Redis & Streams
    redis_url: str = "redis://localhost:6379/0"
    stream_name: str = "opsbridge:jobs"
    dlq_stream_name: str = "opsbridge:dlq"
    retry_zset_key: str = "opsbridge:retry_zset"
    consumer_group: str = "triage-workers"

    # Security
    secret_encryption_key: str = Field(
        default=_INSECURE_DEFAULT_FERNET_KEY,
        description="URL-safe base64-encoded 32-byte Fernet key",
    )
    jwt_secret: str = "change-me-to-a-64-char-random-secret-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720
    cookie_secure: bool = False
    csrf_enabled: bool = True
    metrics_auth_token: str = ""
    login_rate_limit_max_attempts: int = 10
    login_rate_limit_window_seconds: int = 300
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        """Accept JSON array, comma-separated origins, or a single URL string."""
        if isinstance(value, list):
            cleaned = [str(item).strip().rstrip("/") for item in value if str(item).strip()]
            return cleaned or ["http://localhost:3000"]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return ["http://localhost:3000"]
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = [p.strip().strip("'\"") for p in raw.strip("[]").split(",")]
                if isinstance(parsed, list):
                    cleaned = [
                        str(item).strip().rstrip("/") for item in parsed if str(item).strip()
                    ]
                    return cleaned or ["http://localhost:3000"]
            cleaned = [
                part.strip().strip("'\"").rstrip("/") for part in raw.split(",") if part.strip()
            ]
            return cleaned or ["http://localhost:3000"]
        return list(value)

    # Webhook ingestion & limits
    webhook_max_body_bytes: int = 1_048_576  # 1 MiB
    webhook_timestamp_tolerance_seconds: int = 300  # 5 min replay guard
    rate_limit_default_rpm: int = 120
    tenant_meta_cache_ttl_seconds: int = 30

    # Worker reliability
    outbox_sweep_interval_seconds: int = 10
    outbox_stale_seconds: int = 5
    max_job_attempts: int = 5
    retry_base_seconds: float = 2.0
    retry_max_seconds: float = 120.0
    claim_idle_ms: int = 60_000
    worker_batch_size: int = 10
    worker_concurrency: int = 8
    worker_block_ms: int = 2_000
    worker_shutdown_timeout_seconds: int = 25
    worker_health_port: int = 8001

    # Retention & OpenTelemetry
    otel_exporter_otlp_endpoint: str = ""
    otel_service_namespace: str = "opsbridge"
    retention_webhook_days: int = 30
    retention_trace_span_days: int = 30
    retention_dlq_resolved_days: int = 90
    retention_audit_log_days: int = 365
    retention_sweep_interval_seconds: int = 3600

    # AI (Week 2)
    llm_provider: Literal["gemini", "openai", "anthropic", "mock"] = "gemini"
    llm_model: str = "gemini-3.5-flash-lite"
    embedding_model: str = "gemini-embedding-001"
    ai_request_timeout_seconds: float = 25.0
    dry_run_side_effects: bool = True
    gemini_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""

    # Neon Auth (Managed Better Auth JWKS verification for email/OTP/OAuth session exchange)
    neon_auth_base_url: str = ""
    neon_auth_jwks_url: str = ""

    # Seed defaults
    seed_default_admin_password: str = "ChangeMe!Admin123"
    seed_default_engineer_password: str = "ChangeMe!Eng123"
    seed_default_viewer_password: str = "ChangeMe!View123"

    def validate_runtime_security(self) -> None:
        """Fail fast on startup if insecure dev defaults are active in staging/production."""
        if self.environment not in ("staging", "production"):
            return

        if self.secret_encryption_key == _INSECURE_DEFAULT_FERNET_KEY:
            raise RuntimeError(
                "Refusing to start in staging/production with default SECRET_ENCRYPTION_KEY"
            )
        try:
            Fernet(self.secret_encryption_key.encode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Invalid SECRET_ENCRYPTION_KEY Fernet format") from exc

        if (
            self.jwt_secret.startswith(_INSECURE_DEFAULT_JWT_PREFIX)
            or len(self.jwt_secret) < 32
        ):
            raise RuntimeError(
                "JWT_SECRET must be at least 32 random characters in staging/production"
            )

        if "*" in self.cors_origins:
            raise RuntimeError("Wildcard '*' in CORS_ORIGINS is disallowed with credentials")

        if self.environment == "production":
            if not self.cookie_secure:
                raise RuntimeError("COOKIE_SECURE must be true in production")
            if "opsbridge_app_dev" in self.database_url:
                raise RuntimeError("Default dev database credentials are disallowed in production")
            if len(self.metrics_auth_token) < 16:
                raise RuntimeError(
                    "METRICS_AUTH_TOKEN (>=16 chars) is required in production"
                )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
