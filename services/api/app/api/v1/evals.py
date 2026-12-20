"""Eval benchmark history route powering the Next.js regression dashboard."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import desc, select

from app.auth import AuthContext, require_role
from opsbridge_shared.models import EvalRun

router = APIRouter(prefix="/api/v1/evals", tags=["evals"])


class EvalRunRead(BaseModel):
    id: UUID
    git_sha: str
    prompt_version: str
    model_name: str
    dataset_version: str
    total_cases: int
    severity_macro_f1: float
    citation_valid_rate: float
    injection_pass_rate: float
    tool_accuracy: float
    p95_latency_ms: float
    cost_per_1k_usd: float
    passed_gate: bool
    created_at: datetime


@router.get("", response_model=list[EvalRunRead])
async def list_eval_runs(
    request: Request,
    _ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[EvalRunRead]:
    async with request.app.state.session_factory() as session:
        rows = (
            await session.execute(
                select(EvalRun).order_by(desc(EvalRun.created_at)).limit(limit)
            )
        ).scalars().all()
        return [
            EvalRunRead(
                id=row.id,
                git_sha=row.git_sha,
                prompt_version=row.prompt_version,
                model_name=row.model_name,
                dataset_version=row.dataset_version,
                total_cases=row.total_cases,
                severity_macro_f1=row.severity_macro_f1,
                citation_valid_rate=row.citation_valid_rate,
                injection_pass_rate=row.injection_pass_rate,
                tool_accuracy=row.tool_accuracy,
                p95_latency_ms=row.p95_latency_ms,
                cost_per_1k_usd=row.cost_per_1k_usd,
                passed_gate=row.passed_gate,
                created_at=row.created_at,
            )
            for row in rows
        ]
