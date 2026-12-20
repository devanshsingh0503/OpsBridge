"""Hybrid RAG retrieval: pgvector HNSW + PostgreSQL FTS merged via RRF (k=60)."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: UUID
    runbook_title: str
    section_heading: str
    content: str
    rrf_score: float


def fuse_rrf(
    vector_results: list[tuple[UUID, str, str, str]],
    fts_results: list[tuple[UUID, str, str, str]],
    *,
    k: int = 60,
    top_k: int = 5,
) -> list[RetrievedChunk]:
    """Reciprocal Rank Fusion merging dense vector & lexical FTS ranked lists.

    Avoids fragile cosine-vs-ts_rank score normalization across incompatible scales.
    """
    scores: dict[UUID, float] = {}
    payloads: dict[UUID, tuple[str, str, str]] = {}

    for rank, (chunk_id, title, heading, content) in enumerate(vector_results, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
        payloads[chunk_id] = (title, heading, content)

    for rank, (chunk_id, title, heading, content) in enumerate(fts_results, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
        payloads[chunk_id] = (title, heading, content)

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:top_k]
    return [
        RetrievedChunk(
            chunk_id=chunk_id,
            runbook_title=payloads[chunk_id][0],
            section_heading=payloads[chunk_id][1],
            content=payloads[chunk_id][2],
            rrf_score=round(score, 6),
        )
        for chunk_id, score in ranked
    ]


async def hybrid_search_runbooks(
    session: AsyncSession,
    *,
    query_text: str,
    query_embedding: list[float],
    candidate_limit: int = 20,
    top_k: int = 5,
) -> list[RetrievedChunk]:
    """Run tenant-scoped (RLS-enforced) dense vector + FTS search fused via RRF."""
    vec_literal = "[" + ",".join(f"{x:.6f}" for x in query_embedding) + "]"

    vec_rows = (
        await session.execute(
            text(
                """
                SELECT rc.id, r.title, coalesce(rc.section_heading, ''), rc.content
                FROM runbook_chunks rc
                JOIN runbooks r ON r.id = rc.runbook_id
                ORDER BY rc.embedding <=> CAST(:qvec AS vector)
                LIMIT :limit
                """
            ),
            {"qvec": vec_literal, "limit": candidate_limit},
        )
    ).all()

    fts_rows = (
        await session.execute(
            text(
                """
                SELECT rc.id, r.title, coalesce(rc.section_heading, ''), rc.content
                FROM runbook_chunks rc
                JOIN runbooks r ON r.id = rc.runbook_id
                WHERE rc.tsv @@ websearch_to_tsquery('english', :qtext)
                ORDER BY ts_rank_cd(rc.tsv, websearch_to_tsquery('english', :qtext)) DESC
                LIMIT :limit
                """
            ),
            {"qtext": query_text, "limit": candidate_limit},
        )
    ).all()

    vec_list = [(UUID(str(r[0])), str(r[1]), str(r[2]), str(r[3])) for r in vec_rows]
    fts_list = [(UUID(str(r[0])), str(r[1]), str(r[2]), str(r[3])) for r in fts_rows]
    return fuse_rrf(vec_list, fts_list, top_k=top_k)
