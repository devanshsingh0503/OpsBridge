"""Constant-time raw-byte HMAC webhook verification with replay protection."""

import hashlib
import hmac
import time
from collections.abc import Sequence

from opsbridge_shared.schemas import ProviderName


class SignatureVerificationError(ValueError):
    """Raised when webhook signature verification fails."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def verify_github_signature(
    raw_body: bytes,
    secret: str,
    signature_header: str | None,
) -> None:
    """Verify GitHub X-Hub-Signature-256 ('sha256=<hex>') over raw request bytes."""
    if not signature_header:
        raise SignatureVerificationError("missing_header", "Missing X-Hub-Signature-256 header")
    if not signature_header.startswith("sha256="):
        raise SignatureVerificationError("bad_format", "Unsupported GitHub signature scheme")

    provided = signature_header[len("sha256=") :].strip().lower()
    expected = hmac.new(
        secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, provided):
        raise SignatureVerificationError("signature_mismatch", "Invalid GitHub webhook signature")


def verify_stripe_signature(
    raw_body: bytes,
    secret: str,
    signature_header: str | None,
    *,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> None:
    """Verify Stripe-Signature ('t=...,v1=...') with replay protection and rotation support."""
    if not signature_header:
        raise SignatureVerificationError("missing_header", "Missing Stripe-Signature header")

    timestamp_str: str | None = None
    signatures: list[str] = []
    for part in signature_header.split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            timestamp_str = value
        elif key == "v1":
            signatures.append(value.lower())

    if not timestamp_str or not signatures:
        raise SignatureVerificationError("bad_format", "Malformed Stripe-Signature header")

    try:
        timestamp = int(timestamp_str)
    except ValueError as exc:
        raise SignatureVerificationError("bad_timestamp", "Invalid Stripe timestamp") from exc

    now = int(time.time()) if now_timestamp is None else now_timestamp
    if abs(now - timestamp) > tolerance_seconds:
        raise SignatureVerificationError(
            "timestamp_expired", "Stripe webhook timestamp outside tolerance window"
        )

    signed_payload = f"{timestamp}.".encode() + raw_body
    expected = hmac.new(
        secret.encode("utf-8"),
        msg=signed_payload,
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not any(hmac.compare_digest(expected, sig) for sig in signatures):
        raise SignatureVerificationError("signature_mismatch", "Invalid Stripe webhook signature")


def verify_slack_signature(
    raw_body: bytes,
    secret: str,
    signature_header: str | None,
    timestamp_header: str | None,
    *,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> None:
    """Verify Slack X-Slack-Signature ('v0=<hex>') over v0:{ts}:{raw_body}."""
    if not signature_header or not timestamp_header:
        raise SignatureVerificationError(
            "missing_header", "Missing Slack signature or timestamp header"
        )
    if not signature_header.startswith("v0="):
        raise SignatureVerificationError("bad_format", "Unsupported Slack signature version")

    try:
        timestamp = int(timestamp_header.strip())
    except ValueError as exc:
        raise SignatureVerificationError("bad_timestamp", "Invalid Slack timestamp") from exc

    now = int(time.time()) if now_timestamp is None else now_timestamp
    if abs(now - timestamp) > tolerance_seconds:
        raise SignatureVerificationError(
            "timestamp_expired", "Slack webhook timestamp outside tolerance window"
        )

    basestring = f"v0:{timestamp}:".encode() + raw_body
    expected = "v0=" + hmac.new(
        secret.encode("utf-8"),
        msg=basestring,
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, signature_header.strip().lower()):
        raise SignatureVerificationError("signature_mismatch", "Invalid Slack webhook signature")


def verify_webhook_signature_any(
    *,
    provider: ProviderName,
    raw_body: bytes,
    secrets: Sequence[str],
    github_signature: str | None = None,
    stripe_signature: str | None = None,
    slack_signature: str | None = None,
    slack_timestamp: str | None = None,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> None:
    """Verify webhook signature against one or more active secrets (supports rotation overlap)."""
    if not secrets:
        raise SignatureVerificationError("missing_secret", "No active signing secrets configured")

    first_error: SignatureVerificationError | None = None
    for secret in secrets:
        try:
            if provider == "github":
                verify_github_signature(raw_body, secret, github_signature)
            elif provider == "stripe":
                verify_stripe_signature(
                    raw_body,
                    secret,
                    stripe_signature,
                    tolerance_seconds=tolerance_seconds,
                    now_timestamp=now_timestamp,
                )
            elif provider == "slack":
                verify_slack_signature(
                    raw_body,
                    secret,
                    slack_signature,
                    slack_timestamp,
                    tolerance_seconds=tolerance_seconds,
                    now_timestamp=now_timestamp,
                )
            return
        except SignatureVerificationError as exc:
            if first_error is None:
                first_error = exc
            # Header format/timestamp errors do not depend on which secret is tried.
            if exc.reason != "signature_mismatch":
                raise
    assert first_error is not None
    raise first_error
