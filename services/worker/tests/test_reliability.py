"""Unit tests for worker retry classification, full-jitter backoff, and title extraction."""

import random

from pydantic import BaseModel, ValidationError

from app.handlers.triage_handler import derive_incident_title
from app.reliability.retry import (
    PermanentJobError,
    RetryableJobError,
    compute_backoff_seconds,
    is_permanent_error,
)


def test_is_permanent_error_classification() -> None:
    class Sample(BaseModel):
        count: int

    try:
        Sample(count="not-an-int")  # type: ignore[arg-type]
    except ValidationError as exc:
        assert is_permanent_error(exc) is True

    assert is_permanent_error(PermanentJobError("bad tenant")) is True
    assert is_permanent_error(ValueError("bad schema")) is True
    assert is_permanent_error(RetryableJobError("429 rate limit")) is False
    assert is_permanent_error(TimeoutError("network timeout")) is False


def test_compute_backoff_full_jitter_respects_cap() -> None:
    rng = random.Random(42)
    for attempt in range(10):
        delay = compute_backoff_seconds(attempt, base_seconds=2.0, max_seconds=30.0, rng=rng)
        expected_cap = min(30.0, 2.0 * (2**attempt))
        assert 0.0 <= delay <= expected_cap


def test_derive_incident_title_all_providers() -> None:
    gh_title = derive_incident_title(
        "github",
        "issues",
        {"issue": {"title": "Prod API throwing FATAL 53300"}},
    )
    assert gh_title == "[GitHub] Prod API throwing FATAL 53300"

    stripe_title = derive_incident_title(
        "stripe",
        "payment_intent.payment_failed",
        {
            "id": "evt_1",
            "data": {"object": {"last_payment_error": {"message": "Card declined"}}},
        },
    )
    assert stripe_title == "[Stripe] payment_intent.payment_failed: Card declined"

    slack_title = derive_incident_title(
        "slack",
        "app_mention",
        {"event": {"text": "Checkout latency spiked to 4s"}},
    )
    assert slack_title == "[Slack] Checkout latency spiked to 4s"
