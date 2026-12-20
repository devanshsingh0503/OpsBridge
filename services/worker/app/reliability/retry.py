"""Retry classification and exponential backoff with full jitter."""

import random

import httpx
from pydantic import ValidationError


class PermanentJobError(Exception):
    """Unrecoverable job failure; route straight to Dead-Letter Queue without retrying."""


class RetryableJobError(Exception):
    """Transient failure eligible for exponential backoff retry."""


def is_retryable_http_status(status_code: int) -> bool:
    """Return True for transient upstream rate-limit, timeout, or 5xx responses."""
    return status_code in (408, 429) or status_code >= 500


def classify_http_error(exc: httpx.HTTPError, *, context: str = "upstream") -> Exception:
    """Map an httpx error into RetryableJobError or PermanentJobError."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        snippet = exc.response.text[:300]
        if is_retryable_http_status(code):
            return RetryableJobError(f"{context} transient HTTP {code}: {snippet}")
        return PermanentJobError(f"{context} permanent HTTP {code}: {snippet}")
    return RetryableJobError(f"{context} transport error ({type(exc).__name__}): {exc}")


def is_permanent_error(exc: BaseException) -> bool:
    """Distinguish poison payloads / schema violations from transient infrastructure blips."""
    if isinstance(exc, RetryableJobError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return not is_retryable_http_status(exc.response.status_code)
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return False
    return isinstance(exc, (PermanentJobError, ValidationError, ValueError, KeyError, TypeError))


def compute_backoff_seconds(
    attempt: int,
    *,
    base_seconds: float = 2.0,
    max_seconds: float = 120.0,
    rng: random.Random | None = None,
) -> float:
    """Compute AWS-style full-jitter exponential backoff: U(0, min(max, base * 2^attempt))."""
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    cap = min(max_seconds, base_seconds * (2**attempt))
    generator = rng if rng is not None else random
    return generator.uniform(0.0, cap)
