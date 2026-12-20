"""Idempotent CLI indexer loading sample Markdown runbooks into pgvector + FTS."""

import asyncio
from pathlib import Path

from sqlalchemy import select

from opsbridge_shared.config import get_settings
from opsbridge_shared.db import create_engine, create_session_factory, tenant_session
from opsbridge_shared.models import Tenant
from opsbridge_shared.rag import build_embedding_provider, upsert_runbook


async def ingest_directory(tenant_slug: str, directory: Path) -> None:
    settings = get_settings()
    embedder = build_embedding_provider(settings)
    engine = create_engine(settings, admin=False)
    session_factory = create_session_factory(engine)

    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))
        ).scalar_one()

    files = await asyncio.to_thread(lambda: sorted(directory.glob("*.md")))
    updated_docs = 0
    total_chunks = 0
    for path in files:
        text_content = await asyncio.to_thread(path.read_text, encoding="utf-8")
        async with tenant_session(session_factory, tenant.id) as session:
            _, count, updated = await upsert_runbook(
                session,
                tenant_id=tenant.id,
                markdown_text=text_content,
                embedder=embedder,
                source_path=str(path),
            )
            if updated:
                updated_docs += 1
                total_chunks += count

    await engine.dispose()
    print(
        f"[INGEST] tenant={tenant_slug} files={len(files)} "
        f"updated={updated_docs} chunks_written={total_chunks}"
    )


if __name__ == "__main__":
    sample_dir = Path("packages/sample-runbooks")
    asyncio.run(ingest_directory("acme-prod", sample_dir))
