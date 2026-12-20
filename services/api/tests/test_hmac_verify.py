"""Unit tests for raw-byte HMAC webhook verification across GitHub, Stripe, and Slack."""

import hashlib
import hmac

import pytest

from app.services.hmac_verify import (
    SignatureVerificationError,
    verify_github_signature,
    verify_slack_signature,
    verify_stripe_signature,
)


def _hmac_hex(secret: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def test_github_valid_raw_bytes_signature() -> None:
    secret = "whsec_gh_test"
    # Deliberately non-canonical whitespace to verify raw-byte signing is honored.
    raw = b'{  "action": "opened",\n   "number": 42 }'
    sig = f"sha256={_hmac_hex(secret, raw)}"
    verify_github_signature(raw, secret, sig)


def test_github_rejects_tampered_or_missing_signature() -> None:
    secret = "whsec_gh_test"
    raw = b'{"action":"opened"}'
    sig = f"sha256={_hmac_hex(secret, raw)}"

    with pytest.raises(SignatureVerificationError) as exc:
        verify_github_signature(b'{"action":"closed"}', secret, sig)
    assert exc.value.reason == "signature_mismatch"

    with pytest.raises(SignatureVerificationError) as exc_missing:
        verify_github_signature(raw, secret, None)
    assert exc_missing.value.reason == "missing_header"

    with pytest.raises(SignatureVerificationError) as exc_scheme:
        verify_github_signature(raw, secret, "sha1=deadbeef")
    assert exc_scheme.value.reason == "bad_format"


def test_stripe_valid_signature_and_secret_rotation() -> None:
    secret = "whsec_stripe_new"
    ts = 1_700_000_000
    raw = b'{"id":"evt_123","type":"payment_intent.payment_failed"}'
    valid_sig = _hmac_hex(secret, f"{ts}.".encode() + raw)
    # Stripe sends multiple v1 signatures during webhook secret rotation.
    header = f"t={ts},v1=deadbeef,v1={valid_sig}"
    verify_stripe_signature(raw, secret, header, now_timestamp=ts + 120)


def test_stripe_rejects_expired_timestamp() -> None:
    secret = "whsec_stripe_test"
    ts = 1_700_000_000
    raw = b'{"id":"evt_old"}'
    sig = _hmac_hex(secret, f"{ts}.".encode() + raw)
    header = f"t={ts},v1={sig}"
    with pytest.raises(SignatureVerificationError) as exc:
        verify_stripe_signature(raw, secret, header, tolerance_seconds=300, now_timestamp=ts + 301)
    assert exc.value.reason == "timestamp_expired"


def test_slack_valid_and_expired_signature() -> None:
    secret = "whsec_slack_test"
    ts = 1_700_000_000
    raw = b'{"event_id":"Ev123","type":"event_callback"}'
    sig = "v0=" + _hmac_hex(secret, f"v0:{ts}:".encode() + raw)

    verify_slack_signature(raw, secret, sig, str(ts), now_timestamp=ts + 60)

    with pytest.raises(SignatureVerificationError) as exc:
        verify_slack_signature(
            raw,
            secret,
            sig,
            str(ts),
            tolerance_seconds=300,
            now_timestamp=ts + 400,
        )
    assert exc.value.reason == "timestamp_expired"
