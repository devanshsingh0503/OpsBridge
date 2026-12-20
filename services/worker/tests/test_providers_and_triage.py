"""Unit tests for native LLM tool calling, split transactions, DLQ idempotency, and worker."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from app.ai.orchestrator import run_triage_orchestration
from app.ai.provider import (
    AnthropicProvider,
    GeminiProvider,
    OpenAIProvider,
    build_llm_provider,
)
from app.ai.tools import TenantToolRegistry
from app.handlers.triage_handler import handle_job
from app.health import handle_worker_http_request
from app.main import _spawn_job_task, drain_in_flight
from app.rag.hybrid_search import RetrievedChunk
from app.reliability.dlq import send_to_dlq
from app.reliability.retention import prune_expired_records
from app.reliability.retry import PermanentJobError, RetryableJobError, is_permanent_error
from opsbridge_shared.config import Settings
from opsbridge_shared.models import DLQItem, Incident, Tenant, Webhook
from opsbridge_shared.schemas import Citation, JobEnvelope, TriageResult


def _valid_triage_json(chunk_id: str) -> str:
    return json.dumps(
        {
            "severity": "P0",
            "category": "database",
            "root_cause_hypothesis": "Postgres max_connections exhausted (FATAL 53300).",
            "citations": [{"chunk_id": chunk_id, "quote": "Immediate Mitigation"}],
            "confidence": 0.94,
            "recommended_steps": ["Check pg_stat_activity", "Terminate idle transactions"],
            "proposed_action": "page_oncall",
            "needs_human_approval": True,
        }
    )


class _FakeResult:
    """Minimal SQLAlchemy result stub supporting scalar and scalars().all() queries."""

    def __init__(
        self,
        obj: Any = None,
        scalar_list: list[Any] | None = None,
        rowcount: int = 0,
    ) -> None:
        self._obj = obj
        if scalar_list is not None:
            self._list = list(scalar_list)
        else:
            self._list = [] if obj is None else [obj]
        self.rowcount = rowcount

    def scalar_one_or_none(self) -> Any:
        return self._obj

    def scalar_one(self) -> Any:
        return self._obj

    def scalars(self) -> "_FakeResult":
        return self

    def all(self) -> list[Any]:
        return self._list


async def test_gemini_native_tool_calling_preserves_thought_signature() -> None:
    chunk_id = uuid4()
    seen_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert "key=" not in str(request.url)
        assert request.headers["x-goog-api-key"] == "gem-secret"
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)

        if len(seen_requests) == 1:
            assert "tools" in body
            assert "responseMimeType" not in body["generationConfig"]
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "Thinking...", "thought": True},
                                    {
                                        "functionCall": {
                                            "name": "search_runbook",
                                            "args": {"query": "FATAL 53300", "top_k": 3},
                                        },
                                        "thoughtSignature": "sig_opaque_xyz",
                                    },
                                ],
                            }
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 110, "candidatesTokenCount": 25},
                },
            )

        # Verify model turn kept thoughtSignature verbatim and user turn sent functionResponse.
        model_turn = body["contents"][1]
        assert model_turn["role"] == "model"
        assert model_turn["parts"][1]["thoughtSignature"] == "sig_opaque_xyz"
        fn_resp_turn = body["contents"][2]
        assert fn_resp_turn["role"] == "user"
        assert fn_resp_turn["parts"][0]["functionResponse"]["name"] == "search_runbook"

        fenced_json = f"```json\n{_valid_triage_json(str(chunk_id))}\n```"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": fenced_json}],
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 320, "candidatesTokenCount": 90},
            },
        )

    async def _search(_q: str, _k: int) -> list[RetrievedChunk]:
        return [RetrievedChunk(chunk_id, "Postgres Guide", "Mitigation", "Check pg_stat", 0.04)]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = GeminiProvider("gem-secret", "gemini-2.5-flash", http_client=client)
        registry = TenantToolRegistry(tenant_id=uuid4(), search_fn=_search)
        outcome = await run_triage_orchestration(
            llm=llm,
            registry=registry,
            provider="github",
            event_type="issues",
            payload={"issue": {"title": "FATAL 53300"}},
        )

    assert len(seen_requests) == 2
    assert outcome.tool_calls_made == ["search_runbook"]
    assert outcome.invalid_citation_count == 0
    assert len(outcome.result.citations) == 1
    assert outcome.result.citations[0].chunk_id == chunk_id
    assert outcome.total_prompt_tokens == 430
    assert outcome.total_completion_tokens == 115


async def test_openai_native_tool_calling_roundtrip() -> None:
    chunk_id = uuid4()
    seen_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)

        if len(seen_requests) == 1:
            assert "tools" in body
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "refusal": None,
                                "tool_calls": [
                                    {
                                        "id": "call_abc_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_runbook",
                                            "arguments": '{"query": "53300"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 95, "completion_tokens": 20},
                },
            )

        assert body["messages"][2] == {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_abc_1",
                    "type": "function",
                    "function": {"name": "search_runbook", "arguments": '{"query": "53300"}'},
                }
            ],
        }
        assert body["messages"][3]["role"] == "tool"
        assert body["messages"][3]["tool_call_id"] == "call_abc_1"
        final_msg = {"role": "assistant", "content": _valid_triage_json(str(chunk_id))}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": final_msg}],
                "usage": {"prompt_tokens": 210, "completion_tokens": 70},
            },
        )

    async def _search(_q: str, _k: int) -> list[RetrievedChunk]:
        return [RetrievedChunk(chunk_id, "Postgres", "Mitigation", "Pool exhausted", 0.05)]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = OpenAIProvider("sk-test", "gpt-4o-mini", http_client=client)
        registry = TenantToolRegistry(tenant_id=uuid4(), search_fn=_search)
        outcome = await run_triage_orchestration(
            llm=llm,
            registry=registry,
            provider="github",
            event_type="issues",
            payload={"issue": {"title": "FATAL 53300"}},
        )

    assert outcome.tool_calls_made == ["search_runbook"]
    assert outcome.result.citations[0].chunk_id == chunk_id


async def test_anthropic_native_tool_calling_roundtrip() -> None:
    chunk_id = uuid4()
    seen_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "ant-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)

        if len(seen_requests) == 1:
            assert "tools" in body
            return httpx.Response(
                200,
                json={
                    "stop_reason": "tool_use",
                    "content": [
                        {"type": "text", "text": "Looking up runbook."},
                        {
                            "type": "tool_use",
                            "id": "toolu_99",
                            "name": "search_runbook",
                            "input": {"query": "53300"},
                        },
                    ],
                    "usage": {"input_tokens": 120, "output_tokens": 35},
                },
            )

        assert body["messages"][2]["role"] == "user"
        assert body["messages"][2]["content"][0]["type"] == "tool_result"
        assert body["messages"][2]["content"][0]["tool_use_id"] == "toolu_99"
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": _valid_triage_json(str(chunk_id))}],
                "usage": {"input_tokens": 280, "output_tokens": 80},
            },
        )

    async def _search(_q: str, _k: int) -> list[RetrievedChunk]:
        return [RetrievedChunk(chunk_id, "Postgres", "Mitigation", "Pool exhausted", 0.05)]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = AnthropicProvider("ant-key", "claude-3-5-sonnet-latest", http_client=client)
        registry = TenantToolRegistry(tenant_id=uuid4(), search_fn=_search)
        outcome = await run_triage_orchestration(
            llm=llm,
            registry=registry,
            provider="github",
            event_type="issues",
            payload={"issue": {"title": "FATAL 53300"}},
        )

    assert outcome.tool_calls_made == ["search_runbook"]
    assert outcome.result.citations[0].chunk_id == chunk_id


async def test_provider_http_status_classification_and_prod_guard() -> None:
    def rate_limit_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    def auth_error_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid api key")

    def bad_json_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "not json"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(rate_limit_handler)) as client:
        llm = GeminiProvider("k", http_client=client)
        with pytest.raises(RetryableJobError) as exc_info:
            await llm.generate_step(system_prompt="s", user_content="u", tool_results=[])
        assert is_permanent_error(exc_info.value) is False

    async with httpx.AsyncClient(transport=httpx.MockTransport(auth_error_handler)) as client:
        llm = OpenAIProvider("k", http_client=client)
        with pytest.raises(PermanentJobError) as exc_info_perm:
            await llm.generate_step(system_prompt="s", user_content="u", tool_results=[])
        assert is_permanent_error(exc_info_perm.value) is True

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)) as client:
        llm = OpenAIProvider("k", http_client=client)
        with pytest.raises(RetryableJobError):
            await llm.generate_step(system_prompt="s", user_content="u", tool_results=[])

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        build_llm_provider(
            Settings(environment="production", llm_provider="anthropic", anthropic_api_key="")
        )


async def test_handle_job_releases_db_tx_before_llm_and_reraises_retryable() -> None:
    tenant_id = uuid4()
    webhook_id = uuid4()
    incident_id = uuid4()
    trace_id = uuid4()
    envelope = JobEnvelope(
        webhook_id=webhook_id,
        tenant_id=tenant_id,
        provider="github",
        event_type="issues",
        trace_id=trace_id,
        attempt=0,
        enqueued_at=datetime.now(UTC),
    )

    webhook = Webhook(
        id=webhook_id,
        tenant_id=tenant_id,
        provider="github",
        external_delivery_id="deliv-1",
        event_type="issues",
        signature_valid=True,
        raw_headers={},
        raw_payload={"issue": {"title": "FATAL 53300"}},
        trace_id=trace_id,
        status="queued",
        attempts=0,
    )
    tenant = Tenant(
        id=tenant_id,
        slug="acme",
        name="Acme",
        plan="pro",
        rate_limit_rpm=120,
        config_json={},
    )
    incident = Incident(
        id=incident_id,
        tenant_id=tenant_id,
        webhook_id=webhook_id,
        trace_id=trace_id,
        title="[GitHub] FATAL 53300",
        status="triaging",
    )

    tx_depth = 0
    tx_depth_during_llm: list[int] = []
    added_objects: list[Any] = []

    class FakeSession:
        def __init__(self) -> None:
            self.exec_count = 0

        async def execute(self, stmt: Any) -> _FakeResult:
            self.exec_count += 1
            text_sql = str(stmt)
            if "FROM webhooks" in text_sql:
                return _FakeResult(webhook)
            if "FROM tenants" in text_sql:
                return _FakeResult(tenant)
            if "FROM incidents" in text_sql:
                return _FakeResult(incident)
            return _FakeResult(None)

        def add(self, obj: Any) -> None:
            added_objects.append(obj)

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        nonlocal tx_depth
        tx_depth += 1
        try:
            yield FakeSession()
        finally:
            tx_depth -= 1

    async def fake_orchestration(**_kwargs: Any) -> Any:
        tx_depth_during_llm.append(tx_depth)
        raise RetryableJobError("gemini transient HTTP 429")

    with (
        patch("app.handlers.triage_handler.tenant_session", fake_tenant_session),
        patch("app.handlers.triage_handler.run_triage_orchestration", fake_orchestration),
        pytest.raises(RetryableJobError, match="429"),
    ):
        await handle_job(session_factory=MagicMock(), envelope=envelope)

    # DB transaction MUST be closed (depth == 0) while external LLM runs.
    assert tx_depth_during_llm == [0]
    assert any(getattr(o, "span_name", None) == "llm.triage_error" for o in added_objects)


async def test_handle_job_skips_already_finalized_incident() -> None:
    tenant_id = uuid4()
    webhook_id = uuid4()
    trace_id = uuid4()
    envelope = JobEnvelope(
        webhook_id=webhook_id,
        tenant_id=tenant_id,
        provider="github",
        event_type="issues",
        trace_id=trace_id,
        attempt=0,
        enqueued_at=datetime.now(UTC),
    )
    webhook = Webhook(
        id=webhook_id,
        tenant_id=tenant_id,
        provider="github",
        external_delivery_id="deliv-2",
        event_type="issues",
        signature_valid=True,
        raw_headers={},
        raw_payload={"issue": {"title": "Already triaged"}},
        trace_id=trace_id,
        status="processed",
        attempts=1,
    )
    incident = Incident(
        id=uuid4(),
        tenant_id=tenant_id,
        webhook_id=webhook_id,
        trace_id=trace_id,
        title="[GitHub] Already triaged",
        status="awaiting_approval",
    )

    class FakeSession:
        async def execute(self, stmt: Any) -> _FakeResult:
            sql = str(stmt)
            if "FROM webhooks" in sql:
                return _FakeResult(webhook)
            if "FROM tenants" in sql:
                return _FakeResult(None)
            if "FROM incidents" in sql:
                return _FakeResult(incident)
            return _FakeResult(None)

        def add(self, _obj: Any) -> None:
            pass

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    llm_spy = AsyncMock()
    with (
        patch("app.handlers.triage_handler.tenant_session", fake_tenant_session),
        patch("app.handlers.triage_handler.run_triage_orchestration", llm_spy),
    ):
        outcome = await handle_job(session_factory=MagicMock(), envelope=envelope)

    assert outcome == "idempotent_skip"
    llm_spy.assert_not_awaited()


async def test_send_to_dlq_updates_existing_replay_item_without_duplicating() -> None:
    tenant_id = uuid4()
    webhook_id = uuid4()
    dlq_id = uuid4()
    new_trace_id = uuid4()
    existing = DLQItem(
        id=dlq_id,
        tenant_id=tenant_id,
        webhook_id=webhook_id,
        trace_id=uuid4(),
        error_type="TimeoutError",
        error_message="old error",
        attempts=5,
        status="replaying",
        replay_count=1,
    )
    added: list[Any] = []

    class FakeSession:
        async def execute(self, stmt: Any) -> _FakeResult:
            if "FROM dlq_items" in str(stmt):
                return _FakeResult(existing)
            return _FakeResult(None)

        def add(self, obj: Any) -> None:
            added.append(obj)

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    redis_mock = AsyncMock()
    envelope = JobEnvelope(
        webhook_id=webhook_id,
        tenant_id=tenant_id,
        provider="stripe",
        event_type="charge.failed",
        trace_id=new_trace_id,
        dlq_item_id=dlq_id,
        attempt=4,
        enqueued_at=datetime.now(UTC),
    )

    with patch("app.reliability.dlq.tenant_session", fake_tenant_session):
        await send_to_dlq(
            session_factory=MagicMock(),
            redis_client=redis_mock,
            settings=Settings(),
            envelope=envelope,
            exc=RetryableJobError("still 503"),
            attempts=5,
        )

    assert not any(isinstance(item, DLQItem) for item in added)
    assert existing.status == "open"
    assert existing.trace_id == new_trace_id
    assert existing.error_message == "still 503"
    redis_mock.xadd.assert_awaited_once()


async def test_worker_bounded_concurrency_and_graceful_drain() -> None:
    semaphore = asyncio.Semaphore(3)
    in_flight: set[asyncio.Task[None]] = set()
    redis_mock = AsyncMock()
    settings = Settings(worker_concurrency=3)

    async def slow_handle_job(**_kwargs: Any) -> str:
        await asyncio.sleep(0.06)
        return "processed"

    env = JobEnvelope(
        webhook_id=uuid4(),
        tenant_id=uuid4(),
        provider="github",
        event_type="issues",
        trace_id=uuid4(),
        attempt=0,
        enqueued_at=datetime.now(UTC),
    )
    fields = {"envelope": env.model_dump_json()}

    t0 = time.perf_counter()
    with patch("app.main.handle_job", slow_handle_job):
        for i in range(3):
            _spawn_job_task(
                semaphore=semaphore,
                in_flight=in_flight,
                message_id=f"1-{i}",
                fields=fields,
                session_factory=MagicMock(),
                redis_client=redis_mock,
                settings=settings,
                http_client=None,
            )
        await drain_in_flight(in_flight, timeout_seconds=2.0)

    elapsed = time.perf_counter() - t0
    assert elapsed < 0.16
    assert len(in_flight) == 0
    assert redis_mock.xack.await_count == 3


async def test_worker_http_probe_health_ready_and_metrics() -> None:
    stop_event = asyncio.Event()

    class HealthySession:
        async def execute(self, _stmt: Any) -> None:
            return None

    @asynccontextmanager
    async def healthy_sf() -> AsyncIterator[HealthySession]:
        yield HealthySession()

    redis_ok = AsyncMock()
    redis_ok.ping = AsyncMock(return_value=True)

    health_ok = await handle_worker_http_request(
        "GET",
        "/health",
        stop_event=stop_event,
        session_factory=healthy_sf,  # type: ignore[arg-type]
        redis_client=redis_ok,
    )
    assert health_ok.startswith(b"HTTP/1.1 200 OK")

    ready_ok = await handle_worker_http_request(
        "GET",
        "/ready",
        stop_event=stop_event,
        session_factory=healthy_sf,  # type: ignore[arg-type]
        redis_client=redis_ok,
    )
    assert ready_ok.startswith(b"HTTP/1.1 200 OK")

    metrics_resp = await handle_worker_http_request(
        "GET",
        "/metrics",
        stop_event=stop_event,
        session_factory=healthy_sf,  # type: ignore[arg-type]
        redis_client=redis_ok,
    )
    assert metrics_resp.startswith(b"HTTP/1.1 200 OK")
    assert b"opsbridge_worker_jobs_processed_total" in metrics_resp

    stop_event.set()
    health_down = await handle_worker_http_request(
        "GET",
        "/health",
        stop_event=stop_event,
        session_factory=healthy_sf,  # type: ignore[arg-type]
        redis_client=redis_ok,
    )
    assert health_down.startswith(b"HTTP/1.1 503 Service Unavailable")


async def test_orchestrator_forces_human_approval_for_p0_even_if_llm_omits_it() -> None:
    chunk_id = uuid4()

    class PermissiveP0LLM:
        model_name = "test-permissive"

        async def generate_step(
            self,
            *,
            system_prompt: str,
            user_content: str,
            tool_results: list[dict[str, object]],
        ) -> Any:
            from app.ai.provider import LLMResponse

            return LLMResponse(
                result=TriageResult(
                    severity="P0",
                    category="database",
                    root_cause_hypothesis="DB outage",
                    citations=[Citation(chunk_id=chunk_id, quote="Mitigation")],
                    confidence=0.99,
                    proposed_action="page_oncall",
                    needs_human_approval=False,
                ),
                prompt_tokens=100,
                completion_tokens=40,
                model_name=self.model_name,
            )

    async def _search(_q: str, _k: int) -> list[RetrievedChunk]:
        return [RetrievedChunk(chunk_id, "Postgres", "Mitigation", "Check pool", 0.05)]

    registry = TenantToolRegistry(tenant_id=uuid4(), search_fn=_search)
    outcome = await run_triage_orchestration(
        llm=PermissiveP0LLM(),
        registry=registry,
        provider="github",
        event_type="issues",
        payload={"issue": {"title": "FATAL 53300"}},
    )
    assert outcome.result.needs_human_approval is True


async def test_retention_pruner_deletes_aged_rows_per_tenant() -> None:
    tid = uuid4()

    class FakeSession:
        async def execute(self, stmt: Any) -> _FakeResult:
            if "FROM tenants" in str(stmt):
                return _FakeResult(scalar_list=[tid])
            return _FakeResult(rowcount=3)

    @asynccontextmanager
    async def fake_sf() -> AsyncIterator[FakeSession]:
        yield FakeSession()

    @asynccontextmanager
    async def fake_ts(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        yield FakeSession()

    with patch("app.reliability.retention.tenant_session", fake_ts):
        counts = await prune_expired_records(
            session_factory=fake_sf,  # type: ignore[arg-type]
            settings=Settings(),
        )
    assert counts == {
        "trace_spans": 3,
        "dlq_items": 3,
        "incidents": 3,
        "webhooks": 3,
        "audit_logs": 3,
    }
