"""Unit tests for multi-channel incident dispatcher and OTLP telemetry."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest

from opsbridge_shared.dispatcher import dispatch_incident_action, extract_github_issue_ref
from opsbridge_shared.telemetry import export_otlp_spans, format_traceparent, parse_traceparent


async def test_dispatch_pagerduty_and_github_comments_via_mock_transport() -> None:
    calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((str(request.url), body, dict(request.headers)))
        return httpx.Response(202, json={"status": "success"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pd_out = await dispatch_incident_action(
            action="page_oncall",
            incident_id="inc-123",
            title="FATAL 53300",
            severity="P0",
            summary="Connection slots exhausted",
            recommended_steps=["Inspect pg_stat_activity"],
            approved_by="eng@acme.example",
            dry_run=False,
            pagerduty_routing_key="pd-routing-key-secret",
            http_client=client,
        )
        assert pd_out.channel == "pagerduty"
        assert pd_out.mode == "live"

        gh_out = await dispatch_incident_action(
            action="comment_github",
            incident_id="inc-456",
            title="Deploy failed",
            severity="P1",
            summary="Rollback initiated",
            dry_run=False,
            github_token="ghp_test_token_12345",
            raw_payload={"repository": {"full_name": "acme/ops"}, "issue": {"number": 42}},
            http_client=client,
        )
        assert gh_out.channel == "github"
        assert gh_out.mode == "live"

    assert calls[0][0] == "https://events.pagerduty.com/v2/enqueue"
    assert calls[0][1]["routing_key"] == "pd-routing-key-secret"
    assert calls[0][1]["payload"]["severity"] == "critical"

    assert calls[1][0] == "https://api.github.com/repos/acme/ops/issues/42/comments"
    assert calls[1][2]["authorization"] == "Bearer ghp_test_token_12345"


async def test_dispatch_rejects_ssrf_oncall_webhook() -> None:
    with pytest.raises(ValueError, match="SSRF guard"):
        await dispatch_incident_action(
            action="page_oncall",
            incident_id="inc-ssrf",
            title="Test",
            severity="P1",
            summary="Test",
            dry_run=False,
            oncall_webhook_url="https://169.254.169.254/latest/meta-data",
        )


def test_extract_github_issue_ref_and_traceparent() -> None:
    repo, num = extract_github_issue_ref(
        {"repository": {"full_name": "acme/web"}, "pull_request": {"number": 88}}
    )
    assert repo == "acme/web"
    assert num == 88

    tid = uuid4()
    hdr = format_traceparent(tid)
    parsed = parse_traceparent(hdr)
    assert parsed is not None
    assert parsed.trace_id_hex == tid.hex
    assert parse_traceparent("00-00000000000000000000000000000000-1111111111111111-01") is None


async def test_export_otlp_spans_posts_valid_resource_spans() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={})

    trace_id = uuid4()
    tenant_id = uuid4()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await export_otlp_spans(
            endpoint="https://otel.example.com/v1/traces",
            service_name="opsbridge-worker",
            service_namespace="opsbridge",
            trace_id=trace_id,
            tenant_id=tenant_id,
            spans=[
                {
                    "span_name": "llm.triage_step_1",
                    "status": "ok",
                    "started_at": datetime.now(UTC),
                    "duration_ms": Decimal("123.45"),
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "cost_usd": Decimal("0.000100"),
                }
            ],
            http_client=client,
        )

    assert ok is True
    assert len(captured) == 1
    otel_span = captured[0]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert otel_span["traceId"] == trace_id.hex
    assert otel_span["name"] == "llm.triage_step_1"
