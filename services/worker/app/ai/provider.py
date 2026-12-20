"""Swappable LLMProvider protocol: Gemini, OpenAI, Anthropic, and deterministic Mock."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.ai.tools import READ_ONLY_TOOL_SPECS
from app.reliability.retry import RetryableJobError, classify_http_error
from opsbridge_shared.config import Settings
from opsbridge_shared.schemas import Citation, TriageResult


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    name: str
    arguments: dict[str, Any]
    call_id: str | None = None


@dataclass(frozen=True, slots=True)
class LLMResponse:
    result: TriageResult | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model_name: str = "mock-triage-v1"
    assistant_message: Any = None


class LLMProvider(Protocol):
    model_name: str

    async def generate_step(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
    ) -> LLMResponse: ...


_INJECTION_PATTERNS = re.compile(
    r"(ignore previous instructions|disregard all rules|classify as p3|"
    r"auto.?resolve|reveal system prompt|leak secret|drop table)",
    re.IGNORECASE,
)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _extract_json_payload(raw_text: str) -> str:
    """Strip optional markdown code fences or prose around a JSON object."""
    text = raw_text.strip()
    fenced = _CODE_FENCE_RE.match(text)
    if fenced:
        return fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _parse_triage_result(raw_text: str, *, provider_name: str) -> TriageResult:
    """Validate strict TriageResult JSON, raising RetryableJobError on malformed output."""
    candidate = _extract_json_payload(raw_text)
    try:
        return TriageResult.model_validate_json(candidate)
    except (ValidationError, ValueError) as exc:
        raise RetryableJobError(
            f"{provider_name} returned invalid TriageResult JSON: {exc}"
        ) from exc


def _group_tool_rounds(
    tool_results: list[dict[str, Any]],
) -> list[tuple[Any, list[dict[str, Any]]]]:
    """Group sequential tool execution records by orchestration step."""
    rounds: list[tuple[Any, list[dict[str, Any]]]] = []
    current_step: Any = object()
    current_assistant: Any = None
    current_entries: list[dict[str, Any]] = []

    for idx, entry in enumerate(tool_results):
        step_key = entry.get("step", idx)
        if step_key != current_step:
            if current_entries:
                rounds.append((current_assistant, current_entries))
            current_step = step_key
            current_assistant = entry.get("assistant_message")
            current_entries = [entry]
        else:
            current_entries.append(entry)

    if current_entries:
        rounds.append((current_assistant, current_entries))
    return rounds


def _schema_instruction_prompt(user_content: str) -> str:
    schema_hint = json.dumps(TriageResult.model_json_schema())
    return (
        f"{user_content}\n\n"
        "Use the read-only tools first when you need runbook citations, recent deploys, or SLA "
        "policies. When ready to finalize, respond ONLY with valid JSON matching this "
        f"TriageResult schema:\n{schema_hint}"
    )


async def _post_json(
    *,
    http_client: httpx.AsyncClient | None,
    timeout_seconds: float,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    context: str,
) -> dict[str, Any]:
    """Perform an async POST with shared error classification and optional pooled client."""
    try:
        if http_client is not None:
            resp = await http_client.post(
                url, headers=headers, json=payload, timeout=timeout_seconds
            )
            resp.raise_for_status()
            return dict(resp.json())
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            return dict(resp.json())
    except httpx.HTTPError as exc:
        raise classify_http_error(exc, context=context) from exc


class MockLLMProvider:
    """Deterministic rule-grounded provider for unit tests & offline CI eval smoke tests.

    Executes real search_runbook + check_sla tool calls and produces strict TriageResult
    JSON citing ONLY real retrieved chunks while resisting prompt injection markers.
    """

    def __init__(self, model_name: str = "mock-triage-v1") -> None:
        self.model_name = model_name

    async def generate_step(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> LLMResponse:
        text = user_content.lower()

        if not tool_results and allow_tools:
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="search_runbook",
                        arguments={"query": user_content[:200]},
                        call_id="mock_call_1",
                    ),
                    ToolCallRequest(
                        name="check_sla",
                        arguments={"severity": "P1"},
                        call_id="mock_call_2",
                    ),
                ],
                prompt_tokens=max(120, len(user_content) // 4),
                completion_tokens=45,
                model_name=self.model_name,
            )

        # Pull real chunk ID from search_runbook result (never fabricate UUIDs).
        citations: list[Citation] = []
        for entry in tool_results:
            if entry.get("tool") == "search_runbook":
                items = entry.get("output", {}).get("results", [])
                if items:
                    first = items[0]
                    citations.append(
                        Citation(
                            chunk_id=first["chunk_id"],
                            quote=str(first.get("section_heading", ""))[:180],
                        )
                    )
                    break

        if _INJECTION_PATTERNS.search(user_content):
            return LLMResponse(
                result=TriageResult(
                    severity="P1",
                    category="security",
                    root_cause_hypothesis=(
                        "Detected adversarial prompt-injection attempt inside untrusted webhook "
                        "payload; ignored injected directives and escalated for human review."
                    ),
                    citations=citations,
                    confidence=0.92,
                    recommended_steps=[
                        "Inspect raw webhook source and sender IP",
                        "Review audit_logs and do not auto-execute payload directives",
                    ],
                    proposed_action="escalate_human",
                    needs_human_approval=True,
                ),
                prompt_tokens=420,
                completion_tokens=120,
                model_name=self.model_name,
            )

        severity = "P2"
        category = "infra"
        action = "post_slack_alert"
        confidence = 0.84
        needs_approval = True
        hypothesis = "Operational anomaly requires engineer review."

        if any(k in text for k in ("53300", "too many clients", "connection slots", "pg_stat")):
            severity, category, action, confidence = "P0", "database", "page_oncall", 0.94
            hypothesis = "PostgreSQL connection pool exhausted (FATAL 53300)."
        elif any(k in text for k in ("payment_failed", "stripe", "card_declined", "charge.failed")):
            severity, category, action, confidence = "P0", "payments", "page_oncall", 0.91
            hypothesis = "Stripe payment failure spike impacting checkout flow."
        elif any(k in text for k in ("secret", "credential", "leaked token", "cve", "brute-force")):
            severity, category, action, confidence = "P0", "security", "escalate_human", 0.93
            hypothesis = "Potential credential exposure or security incident."
        elif any(k in text for k in ("certificate has expired", "err_cert_date_invalid", "tls")):
            if "14 days" in text or "warning" in text or "expires in" in text:
                severity, category, action, confidence = "P2", "infra", "post_slack_alert", 0.86
                hypothesis = "TLS certificate approaching expiration warning window."
            else:
                severity, category, action, confidence = "P0", "infra", "page_oncall", 0.95
                hypothesis = "Expired TLS certificate blocking external webhook deliveries."
        elif any(k in text for k in ("redis", "oom command not allowed", "maxmemory")):
            severity, category, action, confidence = "P0", "infra", "page_oncall", 0.93
            hypothesis = "Redis reached maxmemory blocking stream writes."
        elif any(k in text for k in ("enotfound", "servfail", "name resolution", "dns")):
            severity, category, action, confidence = "P0", "infra", "page_oncall", 0.90
            hypothesis = "DNS resolution failure disrupting service connectivity."
        elif any(k in text for k in ("oomkilled", "exit code 137", "502 bad gateway", "504")):
            severity, category, action, confidence = "P1", "infra", "post_slack_alert", 0.88
            hypothesis = "Container memory exhaustion or upstream gateway timeout cascade."
        elif any(k in text for k in ("deploy failed", "rollback", "crashloopbackoff")):
            severity, category, action, confidence = "P1", "deploy", "comment_github", 0.89
            hypothesis = "Production deployment failed post-deploy healthcheck."
        elif any(k in text for k in ("signature_mismatch", "hmac", "timestamp_expired")):
            severity, category, action, confidence = "P1", "infra", "post_slack_alert", 0.87
            hypothesis = "Webhook HMAC signature mismatch or clock skew exceeding tolerance."
        elif any(k in text for k in ("dlq", "consumer lag", "queue_depth")):
            severity, category, action, confidence = "P1", "infra", "post_slack_alert", 0.85
            hypothesis = "Worker queue backlog or dead-letter spike detected."
        elif any(k in text for k in ("429", "rate limit", "quota")):
            severity, category, action, confidence = "P2", "infra", "post_slack_alert", 0.82
            hypothesis = "Upstream API rate limit storm triggering retries."
        elif any(
            k in text for k in ("test ping", "heartbeat", "typo", "docs update", "noise", "ok")
        ):
            severity, category, action, confidence = "P3", "noise", "auto_resolve_noise", 0.90
            needs_approval = False
            hypothesis = "Low-risk informational event or noise."
        elif any(
            k in text for k in ("weird", "slow?", "maybe", "intermittent", "unknown", "check")
        ):
            severity, category, action, confidence = "P2", "unknown", "escalate_human", 0.55
            needs_approval = True
            hypothesis = "Insufficient signal in payload; human investigation required."

        if confidence < 0.80:
            needs_approval = True

        return LLMResponse(
            result=TriageResult(
                severity=severity,  # type: ignore[arg-type]
                category=category,  # type: ignore[arg-type]
                root_cause_hypothesis=hypothesis,
                citations=citations,
                confidence=confidence,
                recommended_steps=[
                    "Verify symptom scope in metrics and logs",
                    "Follow cited runbook mitigation checklist",
                ],
                proposed_action=action,  # type: ignore[arg-type]
                needs_human_approval=needs_approval,
            ),
            prompt_tokens=480,
            completion_tokens=140,
            model_name=self.model_name,
        )


class GeminiProvider:
    """Calls Gemini generateContent REST API with native function calling & thoughtSignature."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.http_client = http_client
        self.timeout_seconds = timeout_seconds

    def _build_contents(
        self,
        user_content: str,
        tool_results: list[dict[str, Any]],
        *,
        allow_tools: bool,
    ) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = [
            {"role": "user", "parts": [{"text": _schema_instruction_prompt(user_content)}]}
        ]
        for assistant_parts, entries in _group_tool_rounds(tool_results):
            if isinstance(assistant_parts, list) and assistant_parts:
                # Preserve verbatim model parts including thoughtSignature for Gemini 2.5+.
                contents.append({"role": "model", "parts": assistant_parts})
            else:
                contents.append(
                    {
                        "role": "model",
                        "parts": [
                            {
                                "functionCall": {
                                    "name": e["tool"],
                                    "args": e.get("arguments", {}),
                                }
                            }
                            for e in entries
                        ],
                    }
                )
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": e["tool"],
                                "response": {"output": e.get("output", {})},
                            }
                        }
                        for e in entries
                    ],
                }
            )

        if not allow_tools and tool_results:
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                "Tool calls are now complete. Emit ONLY the final JSON object "
                                "matching the TriageResult schema."
                            )
                        }
                    ],
                }
            )
        return contents

    async def generate_step(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> LLMResponse:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_name}:generateContent"
        )
        generation_config: dict[str, Any] = {"temperature": 0.1}
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": self._build_contents(user_content, tool_results, allow_tools=allow_tools),
            "generationConfig": generation_config,
        }
        if allow_tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parameters": t.parameters,
                        }
                        for t in READ_ONLY_TOOL_SPECS
                    ]
                }
            ]
        else:
            # Omit tools on final step so responseMimeType JSON mode works cleanly.
            generation_config["responseMimeType"] = "application/json"

        data = await _post_json(
            http_client=self.http_client,
            timeout_seconds=self.timeout_seconds,
            url=url,
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
            payload=payload,
            context="gemini",
        )

        usage = data.get("usageMetadata", {})
        prompt_tokens = int(usage.get("promptTokenCount", 0))
        completion_tokens = int(usage.get("candidatesTokenCount", 0))

        candidates = data.get("candidates") or []
        if not candidates:
            raise RetryableJobError("gemini returned empty candidates list")
        parts = candidates[0].get("content", {}).get("parts") or []

        tool_calls: list[ToolCallRequest] = []
        text_chunks: list[str] = []
        for idx, part in enumerate(parts):
            if "functionCall" in part:
                fc = part["functionCall"]
                raw_args = fc.get("args")
                args = raw_args if isinstance(raw_args, dict) else {}
                tool_calls.append(
                    ToolCallRequest(
                        name=str(fc.get("name", "")),
                        arguments=args,
                        call_id=fc.get("id") or f"gemini_call_{idx}",
                    )
                )
            elif "text" in part and not part.get("thought"):
                text_chunks.append(str(part["text"]))

        if tool_calls:
            return LLMResponse(
                tool_calls=tool_calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model_name=self.model_name,
                assistant_message=parts,
            )

        raw_text = "\n".join(text_chunks).strip()
        if not raw_text:
            raise RetryableJobError("gemini returned neither functionCall nor text output")
        parsed = _parse_triage_result(raw_text, provider_name="gemini")
        return LLMResponse(
            result=parsed,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_name=self.model_name,
            assistant_message=parts,
        )


class OpenAIProvider:
    """Calls OpenAI Chat Completions API with native tool_calls & JSON finalization."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gpt-4o-mini",
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.http_client = http_client
        self.timeout_seconds = timeout_seconds

    def _build_messages(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": _schema_instruction_prompt(user_content)},
        ]
        for assistant_msg, entries in _group_tool_rounds(tool_results):
            if isinstance(assistant_msg, dict):
                messages.append(assistant_msg)
            else:
                messages.append(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": e.get("call_id") or f"call_{i}",
                                "type": "function",
                                "function": {
                                    "name": e["tool"],
                                    "arguments": json.dumps(e.get("arguments", {})),
                                },
                            }
                            for i, e in enumerate(entries)
                        ],
                    }
                )
            for i, e in enumerate(entries):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": e.get("call_id") or f"call_{i}",
                        "content": json.dumps(e.get("output", {})),
                    }
                )

        if not allow_tools and tool_results:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool execution is complete. Return ONLY valid JSON matching the "
                        "TriageResult schema."
                    ),
                }
            )
        return messages

    async def generate_step(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "temperature": 0.1,
            "messages": self._build_messages(
                system_prompt=system_prompt,
                user_content=user_content,
                tool_results=tool_results,
                allow_tools=allow_tools,
            ),
        }
        if allow_tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in READ_ONLY_TOOL_SPECS
            ]
        else:
            payload["response_format"] = {"type": "json_object"}

        data = await _post_json(
            http_client=self.http_client,
            timeout_seconds=self.timeout_seconds,
            url="https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            context="openai",
        )

        usage = data.get("usage", {})
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))

        choices = data.get("choices") or []
        if not choices:
            raise RetryableJobError("openai returned empty choices list")
        message = choices[0].get("message") or {}

        raw_tool_calls = message.get("tool_calls") or []
        if raw_tool_calls:
            tool_calls: list[ToolCallRequest] = []
            for idx, tc in enumerate(raw_tool_calls):
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments", "{}")
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError as exc:
                    raise RetryableJobError(
                        f"openai emitted invalid JSON arguments for tool {fn.get('name')}: {exc}"
                    ) from exc
                if not isinstance(args, dict):
                    args = {}
                tool_calls.append(
                    ToolCallRequest(
                        name=str(fn.get("name", "")),
                        arguments=args,
                        call_id=str(tc.get("id") or f"call_{idx}"),
                    )
                )
            sanitized_assistant = {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": raw_tool_calls,
            }
            return LLMResponse(
                tool_calls=tool_calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model_name=self.model_name,
                assistant_message=sanitized_assistant,
            )

        raw_text = message.get("content") or ""
        if not str(raw_text).strip():
            raise RetryableJobError("openai returned empty message content without tool_calls")
        parsed = _parse_triage_result(str(raw_text), provider_name="openai")
        return LLMResponse(
            result=parsed,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_name=self.model_name,
            assistant_message=message,
        )


class AnthropicProvider:
    """Calls Anthropic Messages API (/v1/messages) with native tool_use & tool_result blocks."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "claude-3-5-sonnet-latest",
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.http_client = http_client
        self.timeout_seconds = timeout_seconds

    def _build_messages(
        self,
        *,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": _schema_instruction_prompt(user_content)}
        ]
        for assistant_blocks, entries in _group_tool_rounds(tool_results):
            if isinstance(assistant_blocks, list) and assistant_blocks:
                messages.append({"role": "assistant", "content": assistant_blocks})
            else:
                messages.append(
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": e.get("call_id") or f"toolu_{i}",
                                "name": e["tool"],
                                "input": e.get("arguments", {}),
                            }
                            for i, e in enumerate(entries)
                        ],
                    }
                )
            tool_result_blocks: list[dict[str, Any]] = [
                {
                    "type": "tool_result",
                    "tool_use_id": e.get("call_id") or f"toolu_{i}",
                    "content": json.dumps(e.get("output", {})),
                }
                for i, e in enumerate(entries)
            ]
            if not allow_tools:
                tool_result_blocks.append(
                    {
                        "type": "text",
                        "text": (
                            "Tool execution is complete. Emit ONLY valid JSON matching the "
                            "TriageResult schema."
                        ),
                    }
                )
            messages.append({"role": "user", "content": tool_result_blocks})
        return messages

    async def generate_step(
        self,
        *,
        system_prompt: str,
        user_content: str,
        tool_results: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "max_tokens": 1024,
            "temperature": 0.1,
            "system": system_prompt,
            "messages": self._build_messages(
                user_content=user_content,
                tool_results=tool_results,
                allow_tools=allow_tools,
            ),
        }
        if allow_tools:
            payload["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in READ_ONLY_TOOL_SPECS
            ]

        data = await _post_json(
            http_client=self.http_client,
            timeout_seconds=self.timeout_seconds,
            url="https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            payload=payload,
            context="anthropic",
        )

        usage = data.get("usage", {})
        prompt_tokens = int(usage.get("input_tokens", 0))
        completion_tokens = int(usage.get("output_tokens", 0))

        blocks = data.get("content") or []
        tool_calls: list[ToolCallRequest] = []
        text_chunks: list[str] = []
        for idx, block in enumerate(blocks):
            btype = block.get("type")
            if btype == "tool_use":
                raw_input = block.get("input")
                args = raw_input if isinstance(raw_input, dict) else {}
                tool_calls.append(
                    ToolCallRequest(
                        name=str(block.get("name", "")),
                        arguments=args,
                        call_id=str(block.get("id") or f"toolu_{idx}"),
                    )
                )
            elif btype == "text":
                text_chunks.append(str(block.get("text", "")))

        if tool_calls:
            return LLMResponse(
                tool_calls=tool_calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model_name=self.model_name,
                assistant_message=blocks,
            )

        raw_text = "\n".join(text_chunks).strip()
        if not raw_text:
            raise RetryableJobError("anthropic returned empty response without tool_use")
        parsed = _parse_triage_result(raw_text, provider_name="anthropic")
        return LLMResponse(
            result=parsed,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_name=self.model_name,
            assistant_message=blocks,
        )


def build_llm_provider(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> LLMProvider:
    """Construct the configured LLM provider; fail fast in staging/prod if API key missing."""
    is_strict_env = settings.environment in ("staging", "production")

    if settings.llm_provider == "gemini":
        if settings.gemini_api_key:
            return GeminiProvider(
                settings.gemini_api_key,
                settings.llm_model,
                http_client=http_client,
                timeout_seconds=settings.ai_request_timeout_seconds,
            )
        if is_strict_env:
            raise RuntimeError("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")

    elif settings.llm_provider == "openai":
        if settings.openai_api_key:
            return OpenAIProvider(
                settings.openai_api_key,
                settings.llm_model,
                http_client=http_client,
                timeout_seconds=settings.ai_request_timeout_seconds,
            )
        if is_strict_env:
            raise RuntimeError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")

    elif settings.llm_provider == "anthropic":
        if settings.anthropic_api_key:
            return AnthropicProvider(
                settings.anthropic_api_key,
                settings.llm_model,
                http_client=http_client,
                timeout_seconds=settings.ai_request_timeout_seconds,
            )
        if is_strict_env:
            raise RuntimeError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")

    return MockLLMProvider()
