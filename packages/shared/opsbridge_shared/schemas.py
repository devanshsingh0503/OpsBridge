"""Shared Pydantic v2 contracts used across API gateway, worker, and evals."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

ProviderName = Literal["github", "stripe", "slack"]
CredentialProviderName = Literal["github", "stripe", "slack", "github_api", "pagerduty"]
RoleName = Literal["admin", "engineer", "viewer"]
SeverityLevel = Literal["P0", "P1", "P2", "P3"]


class JobEnvelope(BaseModel):
    """Message contract placed in Redis Streams and outbox_events."""

    webhook_id: UUID
    tenant_id: UUID
    provider: ProviderName
    event_type: str
    trace_id: UUID
    parent_trace_id: UUID | None = None
    dlq_item_id: UUID | None = None
    attempt: int = Field(default=0, ge=0)
    enqueued_at: datetime


class WebhookAcceptedResponse(BaseModel):
    status: Literal["accepted"] = "accepted"
    webhook_id: UUID
    trace_id: UUID


class WebhookDuplicateResponse(BaseModel):
    status: Literal["duplicate"] = "duplicate"
    delivery_id: str


class Citation(BaseModel):
    chunk_id: UUID
    quote: str = Field(max_length=300)


class TriageResult(BaseModel):
    """Strict structured output contract for the Week 2 AI triage engine."""

    severity: SeverityLevel
    category: Literal["infra", "database", "payments", "deploy", "security", "noise", "unknown"]
    root_cause_hypothesis: str = Field(max_length=800)
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    recommended_steps: list[str] = Field(default_factory=list, max_length=5)
    proposed_action: Literal[
        "page_oncall",
        "post_slack_alert",
        "comment_github",
        "auto_resolve_noise",
        "escalate_human",
    ]
    needs_human_approval: bool


class TraceSpanRead(BaseModel):
    id: UUID
    trace_id: UUID
    parent_span_id: UUID | None
    span_name: str
    status: Literal["ok", "error"]
    started_at: datetime
    duration_ms: Decimal
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    metadata_json: dict[str, Any]


class TraceWaterfallResponse(BaseModel):
    trace_id: UUID
    total_duration_ms: Decimal
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cost_usd: Decimal
    spans: list[TraceSpanRead]
