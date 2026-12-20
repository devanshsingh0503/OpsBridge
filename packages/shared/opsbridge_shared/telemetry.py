"""W3C traceparent helpers and lightweight OTLP/HTTP JSON trace exporter."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx

from opsbridge_shared.logging import get_logger

logger = get_logger(__name__)

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


@dataclass(frozen=True, slots=True)
class TraceParentContext:
    trace_id_hex: str
    parent_span_id_hex: str
    trace_flags: str


def parse_traceparent(header: str | None) -> TraceParentContext | None:
    """Parse W3C traceparent header ('00-<32hex>-<16hex>-<2hex>')."""
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if not match:
        return None
    trace_id, span_id, flags = match.groups()
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return TraceParentContext(trace_id_hex=trace_id, parent_span_id_hex=span_id, trace_flags=flags)


def uuid_to_otel_span_id(value: UUID) -> str:
    return value.hex[:16]


def format_traceparent(trace_id: UUID, span_id: str = "01" * 8) -> str:
    return f"00-{trace_id.hex}-{span_id[:16]}-01"


def _deterministic_span_id(seed_str: str) -> str:
    return hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:16]


async def export_otlp_spans(
    *,
    endpoint: str,
    service_name: str,
    service_namespace: str,
    trace_id: UUID,
    tenant_id: UUID,
    spans: list[dict[str, Any]],
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """Best-effort async OTLP/HTTP JSON span export (never blocks core triage path)."""
    clean_endpoint = endpoint.strip()
    if not clean_endpoint or not spans:
        return False

    otel_spans: list[dict[str, Any]] = []
    for idx, span in enumerate(spans):
        started_at: datetime = span["started_at"]
        duration_ms = float(span["duration_ms"])
        start_ns = int(started_at.timestamp() * 1_000_000_000)
        end_ns = start_ns + max(10_000, int(duration_ms * 1_000_000))
        attrs = [
            {"key": "opsbridge.tenant_id", "value": {"stringValue": str(tenant_id)}},
            {
                "key": "opsbridge.prompt_tokens",
                "value": {"intValue": str(span.get("prompt_tokens", 0))},
            },
            {
                "key": "opsbridge.completion_tokens",
                "value": {"intValue": str(span.get("completion_tokens", 0))},
            },
            {"key": "opsbridge.cost_usd", "value": {"stringValue": str(span.get("cost_usd", "0"))}},
        ]
        otel_spans.append(
            {
                "traceId": trace_id.hex,
                "spanId": _deterministic_span_id(f"{trace_id.hex}:{span['span_name']}:{idx}"),
                "name": str(span["span_name"]),
                "kind": 1,
                "startTimeUnixNano": str(start_ns),
                "endTimeUnixNano": str(end_ns),
                "attributes": attrs,
                "status": {"code": 2 if span.get("status") == "error" else 1},
            }
        )

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": service_name}},
                        {"key": "service.namespace", "value": {"stringValue": service_namespace}},
                    ]
                },
                "scopeSpans": [{"scope": {"name": "opsbridge"}, "spans": otel_spans}],
            }
        ]
    }

    try:
        headers = {"Content-Type": "application/json"}
        if http_client is not None:
            resp = await http_client.post(
                clean_endpoint, headers=headers, json=payload, timeout=3.0
            )
            resp.raise_for_status()
        else:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.post(clean_endpoint, headers=headers, json=payload)
                resp.raise_for_status()
        return True
    except Exception as exc:
        logger.warning("otlp_export_failed", endpoint=clean_endpoint, error=str(exc))
        return False
