"""Grounded AI triage orchestrator with prompt-injection framing & citation verification."""

import inspect
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from app.ai.pricing import compute_cost_usd
from app.ai.provider import LLMProvider, LLMResponse
from app.ai.tools import TenantToolRegistry
from app.reliability.retry import RetryableJobError
from opsbridge_shared.schemas import Citation, TriageResult

PROMPT_VERSION = "triage_v1"
_PROMPT_PATH = Path(__file__).parent / "prompts" / "triage_v1.md"


def load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


def wrap_untrusted_payload(provider: str, event_type: str, payload: dict[str, Any]) -> str:
    """Explicitly delimit untrusted external webhook data to mitigate prompt injection."""
    serialized = json.dumps(payload, indent=2)[:6000]
    return (
        f"Provider: {provider}\n"
        f"Event Type: {event_type}\n"
        "<untrusted_event_data>\n"
        f"{serialized}\n"
        "</untrusted_event_data>"
    )


def verify_citations(
    citations: list[Citation],
    retrieved_chunk_ids: set[UUID],
) -> tuple[list[Citation], int]:
    """Server-side anti-hallucination check: keep ONLY chunk_ids actually retrieved."""
    valid: list[Citation] = []
    invalid_count = 0
    for citation in citations:
        if citation.chunk_id in retrieved_chunk_ids:
            valid.append(citation)
        else:
            invalid_count += 1
    return valid, invalid_count


@dataclass(frozen=True, slots=True)
class RecordedSpan:
    span_name: str
    status: str
    started_at: datetime
    duration_ms: Decimal
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    metadata_json: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OrchestrationOutcome:
    result: TriageResult
    prompt_version: str
    model_name: str
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cost_usd: Decimal
    invalid_citation_count: int
    tool_calls_made: list[str]
    spans: list[RecordedSpan]


async def _invoke_llm_step(
    llm: LLMProvider,
    *,
    system_prompt: str,
    user_content: str,
    tool_results: list[dict[str, Any]],
    allow_tools: bool,
) -> LLMResponse:
    """Invoke LLMProvider.generate_step while preserving compatibility with 3-arg test doubles."""
    params = inspect.signature(llm.generate_step).parameters
    if "allow_tools" in params:
        return await llm.generate_step(  # type: ignore[call-arg]
            system_prompt=system_prompt,
            user_content=user_content,
            tool_results=tool_results,
            allow_tools=allow_tools,
        )
    return await llm.generate_step(
        system_prompt=system_prompt,
        user_content=user_content,
        tool_results=tool_results,
    )


async def run_triage_orchestration(
    *,
    llm: LLMProvider,
    registry: TenantToolRegistry,
    provider: str,
    event_type: str,
    payload: dict[str, Any],
    max_steps: int = 4,
    approval_confidence_threshold: float = 0.80,
) -> OrchestrationOutcome:
    """Execute bounded read-only tool loop, validate citations, and track exact token cost."""
    system_prompt = load_system_prompt()
    user_content = wrap_untrusted_payload(provider, event_type, payload)

    tool_results: list[dict[str, Any]] = []
    spans: list[RecordedSpan] = []
    total_prompt = 0
    total_completion = 0
    total_cost = Decimal("0")
    final_result: TriageResult | None = None

    for step in range(max_steps):
        allow_tools = step < max_steps - 1
        step_started = datetime.now(UTC)
        t0 = time.perf_counter()
        llm_resp = await _invoke_llm_step(
            llm,
            system_prompt=system_prompt,
            user_content=user_content,
            tool_results=tool_results,
            allow_tools=allow_tools,
        )
        llm_ms = Decimal(str(round((time.perf_counter() - t0) * 1000, 2)))
        step_cost = compute_cost_usd(
            llm_resp.model_name,
            llm_resp.prompt_tokens,
            llm_resp.completion_tokens,
        )
        total_prompt += llm_resp.prompt_tokens
        total_completion += llm_resp.completion_tokens
        total_cost += step_cost

        spans.append(
            RecordedSpan(
                span_name=f"llm.triage_step_{step + 1}",
                status="ok",
                started_at=step_started,
                duration_ms=max(llm_ms, Decimal("0.01")),
                prompt_tokens=llm_resp.prompt_tokens,
                completion_tokens=llm_resp.completion_tokens,
                cost_usd=step_cost,
                metadata_json={"model": llm_resp.model_name, "prompt_version": PROMPT_VERSION},
            )
        )

        if llm_resp.result is not None:
            final_result = llm_resp.result
            break

        if not llm_resp.tool_calls:
            break

        for tc in llm_resp.tool_calls:
            tool_started = datetime.now(UTC)
            tt0 = time.perf_counter()
            try:
                output = await registry.execute(tc.name, tc.arguments)
                tool_status = "ok"
            except Exception as exc:
                output = {"error": str(exc)}
                tool_status = "error"
            tool_ms = Decimal(str(round((time.perf_counter() - tt0) * 1000, 2)))
            tool_results.append(
                {
                    "tool": tc.name,
                    "call_id": tc.call_id,
                    "arguments": tc.arguments,
                    "output": output,
                    "step": step,
                    "assistant_message": llm_resp.assistant_message,
                }
            )
            spans.append(
                RecordedSpan(
                    span_name=f"tool.{tc.name}",
                    status=tool_status,
                    started_at=tool_started,
                    duration_ms=max(tool_ms, Decimal("0.01")),
                    metadata_json={"arguments_keys": list(tc.arguments.keys())},
                )
            )

    if final_result is None:
        raise RetryableJobError(f"LLM failed to emit TriageResult within max_steps={max_steps}")

    # Enforce server-side citation validity & confidence-based human approval gate.
    valid_citations, invalid_count = verify_citations(
        final_result.citations,
        registry.retrieved_chunk_ids,
    )
    needs_approval = final_result.needs_human_approval
    adjusted_confidence = final_result.confidence
    if invalid_count > 0:
        needs_approval = True
        adjusted_confidence = round(min(adjusted_confidence, 0.50), 2)
    if adjusted_confidence < approval_confidence_threshold:
        needs_approval = True
    if final_result.severity in ("P0", "P1") or final_result.proposed_action in (
        "page_oncall",
        "comment_github",
        "escalate_human",
    ):
        needs_approval = True

    verified_result = final_result.model_copy(
        update={
            "citations": valid_citations,
            "confidence": adjusted_confidence,
            "needs_human_approval": needs_approval,
        }
    )

    return OrchestrationOutcome(
        result=verified_result,
        prompt_version=PROMPT_VERSION,
        model_name=llm.model_name,
        total_prompt_tokens=total_prompt,
        total_completion_tokens=total_completion,
        total_cost_usd=total_cost,
        invalid_citation_count=invalid_count,
        tool_calls_made=list(registry.tool_calls_made),
        spans=spans,
    )
