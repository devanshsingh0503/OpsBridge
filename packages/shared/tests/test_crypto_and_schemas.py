"""Unit tests for shared encryption, secret masking, and strict Pydantic schemas."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from opsbridge_shared.crypto import (
    SecretDecryptionError,
    decrypt_secret,
    encrypt_secret,
    mask_secret,
)
from opsbridge_shared.schemas import JobEnvelope, TriageResult


def test_encrypt_decrypt_roundtrip() -> None:
    key = Fernet.generate_key().decode("utf-8")
    plaintext = "whsec_super_secret_value_12345"
    ciphertext = encrypt_secret(plaintext, key)
    assert ciphertext != plaintext.encode("utf-8")
    assert decrypt_secret(ciphertext, key) == plaintext


def test_decrypt_with_wrong_key_raises() -> None:
    key_a = Fernet.generate_key().decode("utf-8")
    key_b = Fernet.generate_key().decode("utf-8")
    ciphertext = encrypt_secret("whsec_abc", key_a)
    with pytest.raises(SecretDecryptionError):
        decrypt_secret(ciphertext, key_b)


def test_mask_secret_keeps_prefix_and_suffix() -> None:
    assert mask_secret("whsec_0123456789abcdef") == "whsec_...cdef"
    assert mask_secret("abcd") == "****"


def test_job_envelope_json_roundtrip() -> None:
    env = JobEnvelope(
        webhook_id=uuid4(),
        tenant_id=uuid4(),
        provider="github",
        event_type="issues",
        trace_id=uuid4(),
        attempt=2,
        enqueued_at=datetime.now(UTC),
    )
    decoded = JobEnvelope.model_validate_json(env.model_dump_json())
    assert decoded == env


def test_triage_result_rejects_invalid_severity_and_confidence() -> None:
    with pytest.raises(ValidationError):
        TriageResult(
            severity="CRITICAL",  # type: ignore[arg-type]
            category="database",
            root_cause_hypothesis="pool exhausted",
            confidence=1.5,
            proposed_action="page_oncall",
            needs_human_approval=True,
        )
