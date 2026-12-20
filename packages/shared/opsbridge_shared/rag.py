"""Shared heading-aware Markdown chunker, swappable embedders, and idempotent upsert."""

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from opsbridge_shared.config import Settings
from opsbridge_shared.models import EMBEDDING_DIM, Runbook, RunbookChunk

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_TOKEN_RE = re.compile(r"[a-z0-9_.:-]+")


@dataclass(frozen=True, slots=True)
class RunbookChunkData:
    chunk_index: int
    section_heading: str
    content: str
    token_count: int


def compute_content_hash(markdown_text: str) -> str:
    """SHA-256 hash used to skip re-embedding unchanged runbooks."""
    return hashlib.sha256(markdown_text.encode("utf-8")).hexdigest()


def estimate_tokens(text: str) -> int:
    """Lightweight whitespace/char token approximation (~4 chars per token)."""
    return max(1, (len(text) + 3) // 4)


def extract_title(markdown_text: str, fallback_title: str) -> str:
    for line in markdown_text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match and len(match.group(1)) == 1:
            return match.group(2).strip()
    return fallback_title


def chunk_markdown(
    markdown_text: str,
    *,
    doc_title: str | None = None,
    max_chunk_chars: int = 1600,
    overlap_chars: int = 200,
) -> list[RunbookChunkData]:
    """Split Markdown by ##/### headings and prefix each chunk with document context."""
    title = doc_title or extract_title(markdown_text, "Runbook")
    sections: list[tuple[str, list[str]]] = []
    current_heading = title
    buffer: list[str] = []

    for line in markdown_text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match and len(match.group(1)) == 1:
            # H1 is already prepended as document title; skip to avoid an empty chunk.
            continue
        if match and len(match.group(1)) >= 2:
            if buffer and any(part.strip() for part in buffer):
                sections.append((current_heading, buffer))
            current_heading = match.group(2).strip()
            buffer = []
        else:
            buffer.append(line)

    if buffer and any(part.strip() for part in buffer):
        sections.append((current_heading, buffer))

    chunks: list[RunbookChunkData] = []
    for heading, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue

        prefix = f"Document: {title}\nSection: {heading}\n\n"
        if len(body) <= max_chunk_chars:
            full_text = prefix + body
            chunks.append(
                RunbookChunkData(
                    chunk_index=len(chunks),
                    section_heading=heading[:300],
                    content=full_text,
                    token_count=estimate_tokens(full_text),
                )
            )
            continue

        start = 0
        while start < len(body):
            end = min(len(body), start + max_chunk_chars)
            piece = body[start:end].strip()
            if piece:
                full_text = prefix + piece
                chunks.append(
                    RunbookChunkData(
                        chunk_index=len(chunks),
                        section_heading=heading[:300],
                        content=full_text,
                        token_count=estimate_tokens(full_text),
                    )
                )
            if end >= len(body):
                break
            start = max(end - overlap_chars, start + 1)

    return chunks


class EmbeddingProvider(Protocol):
    model_name: str

    async def embed_texts(self, texts: list[str]) -> list[list[float]]: ...


class LocalHashEmbeddingProvider:
    """Deterministic unit-normalized feature-hashing embeddings for offline tests & CI."""

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim
        self.model_name = f"local-hash-{dim}"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            tokens = _TOKEN_RE.findall(text.lower())
            for token in tokens:
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % self.dim
                sign = 1.0 if digest[4] % 2 == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors


class OpenAIEmbeddingProvider:
    """Calls OpenAI /v1/embeddings with strict timeout and exact vector dimension."""

    def __init__(self, api_key: str, model: str = "text-embedding-3-small") -> None:
        self.api_key = api_key
        self.model = model
        self.model_name = model

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.openai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "input": texts, "dimensions": EMBEDDING_DIM},
            )
            resp.raise_for_status()
            data = resp.json()["data"]
            return [item["embedding"] for item in sorted(data, key=lambda x: x["index"])]


class GeminiEmbeddingProvider:
    """Calls Gemini batchEmbedContents with native outputDimensionality and L2 normalization."""

    def __init__(self, api_key: str, model: str = "gemini-embedding-001") -> None:
        self.api_key = api_key
        self.model = model
        self.model_name = model

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:batchEmbedContents"
        )
        requests_payload = [
            {
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": EMBEDDING_DIM,
            }
            for text in texts
        ]
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": self.api_key},
                json={"requests": requests_payload},
            )
            resp.raise_for_status()
            raw_embeddings = resp.json()["embeddings"]

        results: list[list[float]] = []
        for item in raw_embeddings:
            values: list[float] = list(item["values"])
            if len(values) < EMBEDDING_DIM:
                values.extend([0.0] * (EMBEDDING_DIM - len(values)))
            else:
                values = values[:EMBEDDING_DIM]
            norm = math.sqrt(sum(v * v for v in values)) or 1.0
            results.append([v / norm for v in values])
        return results


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Select embedding backend based on config; fail fast in staging/production if unconfigured."""
    if settings.llm_provider == "openai":
        if settings.openai_api_key:
            return OpenAIEmbeddingProvider(settings.openai_api_key, settings.embedding_model)
        if settings.environment in ("staging", "production"):
            raise RuntimeError("OPENAI_API_KEY is required for embeddings in staging/production")
    if settings.llm_provider == "gemini":
        if settings.gemini_api_key:
            return GeminiEmbeddingProvider(settings.gemini_api_key, settings.embedding_model)
        if settings.environment in ("staging", "production"):
            raise RuntimeError("GEMINI_API_KEY is required for embeddings in staging/production")
    if settings.llm_provider == "anthropic":
        if settings.openai_api_key:
            return OpenAIEmbeddingProvider(settings.openai_api_key, settings.embedding_model)
        if settings.gemini_api_key:
            return GeminiEmbeddingProvider(settings.gemini_api_key, settings.embedding_model)
        if settings.environment in ("staging", "production"):
            raise RuntimeError(
                "OPENAI_API_KEY or GEMINI_API_KEY is required for embeddings when "
                "LLM_PROVIDER=anthropic in staging/production"
            )
    return LocalHashEmbeddingProvider()


async def upsert_runbook(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    markdown_text: str,
    embedder: EmbeddingProvider,
    source_path: str | None = None,
    title_override: str | None = None,
) -> tuple[Runbook, int, bool]:
    """Upsert runbook & chunks if content_hash or embedding_model changed."""
    title = title_override or extract_title(markdown_text, "Untitled Runbook")
    content_hash = compute_content_hash(markdown_text)
    embedder_model = getattr(embedder, "model_name", None)

    existing = (
        await session.execute(select(Runbook).where(Runbook.title == title))
    ).scalar_one_or_none()

    if (
        existing is not None
        and existing.content_hash == content_hash
        and (embedder_model is None or existing.embedding_model == embedder_model)
    ):
        return existing, 0, False

    if existing is None:
        runbook = Runbook(
            tenant_id=tenant_id,
            title=title,
            source_path=source_path,
            content_hash=content_hash,
            embedding_model=embedder_model,
        )
        session.add(runbook)
        await session.flush()
    else:
        runbook = existing
        runbook.content_hash = content_hash
        runbook.source_path = source_path
        runbook.embedding_model = embedder_model
        await session.execute(delete(RunbookChunk).where(RunbookChunk.runbook_id == runbook.id))

    chunks = chunk_markdown(markdown_text, doc_title=title)
    embeddings = await embedder.embed_texts([c.content for c in chunks]) if chunks else []

    for chunk, embedding in zip(chunks, embeddings, strict=True):
        session.add(
            RunbookChunk(
                tenant_id=tenant_id,
                runbook_id=runbook.id,
                chunk_index=chunk.chunk_index,
                section_heading=chunk.section_heading,
                content=chunk.content,
                token_count=chunk.token_count,
                embedding=embedding,
            )
        )
    return runbook, len(chunks), True
