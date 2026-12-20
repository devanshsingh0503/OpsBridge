"""Tenant-scoped runbook list and Markdown upload/indexing endpoints."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select

from app.auth import AuthContext, require_role
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.db import tenant_session
from opsbridge_shared.models import AuditLog, Runbook, RunbookChunk
from opsbridge_shared.rag import build_embedding_provider, upsert_runbook

router = APIRouter(prefix="/api/v1/runbooks", tags=["runbooks"])


class RunbookRead(BaseModel):
    id: UUID
    title: str
    content_hash: str
    chunk_count: int
    created_at: datetime


class RunbookUploadRequest(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    markdown_content: str = Field(min_length=10, max_length=200_000)


class RunbookUploadResponse(BaseModel):
    id: UUID
    title: str
    chunks_written: int
    updated: bool


@router.get("", response_model=list[RunbookRead])
async def list_runbooks(
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer", "viewer"))],
) -> list[RunbookRead]:
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        rows = (
            await session.execute(
                select(
                    Runbook.id,
                    Runbook.title,
                    Runbook.content_hash,
                    Runbook.created_at,
                    func.count(RunbookChunk.id).label("chunk_count"),
                )
                .outerjoin(RunbookChunk, RunbookChunk.runbook_id == Runbook.id)
                .group_by(Runbook.id)
                .order_by(desc(Runbook.created_at))
            )
        ).all()
        return [
            RunbookRead(
                id=r.id,
                title=r.title,
                content_hash=r.content_hash,
                chunk_count=int(r.chunk_count),
                created_at=r.created_at,
            )
            for r in rows
        ]


@router.post("", response_model=RunbookUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_runbook(
    body: RunbookUploadRequest,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "engineer"))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RunbookUploadResponse:
    embedder = build_embedding_provider(settings)
    async with tenant_session(request.app.state.session_factory, ctx.tenant_id) as session:
        runbook, chunk_count, updated = await upsert_runbook(
            session,
            tenant_id=ctx.tenant_id,
            markdown_text=body.markdown_content,
            embedder=embedder,
            source_path="api_upload",
            title_override=body.title,
        )
        if chunk_count == 0 and updated:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Runbook markdown produced zero indexable sections",
            )
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="runbook.upsert",
                resource_type="runbook",
                resource_id=runbook.id,
                details_json={"title": runbook.title, "chunks": chunk_count, "updated": updated},
            )
        )
        return RunbookUploadResponse(
            id=runbook.id,
            title=runbook.title,
            chunks_written=chunk_count,
            updated=updated,
        )
