"""Tenant-bound, strictly read-only tools exposed to the LLM triage orchestrator.

SECURITY INVARIANT: `tenant_id` is captured server-side via closure. It is NEVER
exposed as an LLM tool parameter, preventing prompt-injection cross-tenant reads.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.rag.hybrid_search import RetrievedChunk

SLA_TABLE: dict[str, dict[str, Any]] = {
    "P0": {"ack_minutes": 5, "resolve_hours": 1, "escalation": "page_oncall_immediately"},
    "P1": {"ack_minutes": 15, "resolve_hours": 4, "escalation": "slack_and_oncall"},
    "P2": {"ack_minutes": 60, "resolve_hours": 24, "escalation": "slack_channel"},
    "P3": {"ack_minutes": 1440, "resolve_hours": 72, "escalation": "ticket_only"},
}


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


READ_ONLY_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="search_runbook",
        description="Search the current tenant's engineering runbooks using hybrid vector+FTS.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Error code or symptom summary"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 5, "default": 5},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        name="get_recent_deploy",
        description="Fetch recent deployment metadata for the current tenant (read-only).",
        parameters={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "lookback_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24},
            },
            "required": ["service"],
        },
    ),
    ToolSpec(
        name="check_sla",
        description="Return the tenant SLA response target and escalation policy for a severity.",
        parameters={
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["P0", "P1", "P2", "P3"]},
            },
            "required": ["severity"],
        },
    ),
)

SearchRunbookFn = Callable[[str, int], Awaitable[list[RetrievedChunk]]]
RecentDeployFn = Callable[[str, int], Awaitable[dict[str, Any]]]


class TenantToolRegistry:
    """Executes allowlisted read-only tools and tracks retrieved chunk IDs for verification."""

    def __init__(
        self,
        *,
        tenant_id: UUID,
        search_fn: SearchRunbookFn,
        recent_deploy_fn: RecentDeployFn | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._search_fn = search_fn
        self._recent_deploy_fn = recent_deploy_fn
        self.retrieved_chunk_ids: set[UUID] = set()
        self.tool_calls_made: list[str] = []

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        # Hard allowlist — reject any unknown/write tool name.
        if tool_name == "search_runbook":
            query = str(arguments.get("query", ""))[:400]
            top_k = max(1, min(int(arguments.get("top_k", 5)), 5))
            chunks = await self._search_fn(query, top_k)
            for chunk in chunks:
                self.retrieved_chunk_ids.add(chunk.chunk_id)
            self.tool_calls_made.append(tool_name)
            return {
                "results": [
                    {
                        "chunk_id": str(c.chunk_id),
                        "runbook_title": c.runbook_title,
                        "section_heading": c.section_heading,
                        "content": c.content[:800],
                        "rrf_score": c.rrf_score,
                    }
                    for c in chunks
                ]
            }

        if tool_name == "get_recent_deploy":
            service = str(arguments.get("service", "api"))[:120]
            hours = max(1, min(int(arguments.get("lookback_hours", 24)), 168))
            self.tool_calls_made.append(tool_name)
            if self._recent_deploy_fn is not None:
                return await self._recent_deploy_fn(service, hours)
            return {
                "tenant_id": str(self._tenant_id),
                "service": service,
                "lookback_hours": hours,
                "recent_deploys": [],
                "note": "No deploy record stored in lookback window",
            }

        if tool_name == "check_sla":
            severity = str(arguments.get("severity", "P2")).upper()
            policy = SLA_TABLE.get(severity, SLA_TABLE["P2"])
            self.tool_calls_made.append(tool_name)
            return {"severity": severity, **policy}

        raise ValueError(f"Blocked unauthorized or unknown tool call: '{tool_name}'")
