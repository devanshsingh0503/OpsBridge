"""Automated 50-case OpsBridge evaluation runner & CI regression gate.

Usage:
    PYTHONPATH=services/worker uv run python evals/run_eval.py --provider mock
    PYTHONPATH=services/worker uv run python evals/run_eval.py --provider gemini --pg-rag --save-db
"""

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select

# Allow running cleanly from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "services" / "worker") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "services" / "worker"))
if str(REPO_ROOT / "evals") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "evals"))

from scorers import CaseResult, summarize_results  # noqa: E402

from app.ai.orchestrator import PROMPT_VERSION, run_triage_orchestration  # noqa: E402
from app.ai.provider import (  # noqa: E402
    AnthropicProvider,
    GeminiProvider,
    LLMProvider,
    MockLLMProvider,
    OpenAIProvider,
)
from app.ai.tools import TenantToolRegistry  # noqa: E402
from app.rag.chunker import chunk_markdown, extract_title  # noqa: E402
from app.rag.embedder import LocalHashEmbeddingProvider, build_embedding_provider  # noqa: E402
from app.rag.hybrid_search import (  # noqa: E402
    RetrievedChunk,
    fuse_rrf,
    hybrid_search_runbooks,
)
from app.reliability.retry import RetryableJobError  # noqa: E402
from opsbridge_shared.config import get_settings  # noqa: E402
from opsbridge_shared.db import create_engine, create_session_factory, tenant_session  # noqa: E402
from opsbridge_shared.models import EvalRun, Tenant  # noqa: E402

_WORD_RE = re.compile(r"[a-z0-9_.:-]+")


async def _build_in_memory_runbook_index() -> (
    list[tuple[UUID, str, str, str, list[float], set[str]]]
):
    """Load sample Markdown runbooks into an in-memory dense + lexical index."""
    embedder = LocalHashEmbeddingProvider()
    records: list[tuple[UUID, str, str, str, list[float], set[str]]] = []
    texts: list[str] = []
    meta: list[tuple[UUID, str, str, str]] = []

    for path in sorted((REPO_ROOT / "packages" / "sample-runbooks").glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        title = extract_title(raw, path.stem)
        for chunk in chunk_markdown(raw, doc_title=title):
            meta.append((uuid4(), title, chunk.section_heading, chunk.content))
            texts.append(chunk.content)

    embeddings = await embedder.embed_texts(texts)
    for (cid, title, heading, content), vec in zip(meta, embeddings, strict=True):
        tokens = set(_WORD_RE.findall(f"{heading} {content}".lower()))
        records.append((cid, title, heading, content, vec, tokens))
    return records


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _select_provider(name: str, *, http_client: httpx.AsyncClient) -> LLMProvider:
    settings = get_settings()
    if name == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is required for --provider gemini")
        return GeminiProvider(
            settings.gemini_api_key,
            settings.llm_model,
            http_client=http_client,
            timeout_seconds=settings.ai_request_timeout_seconds,
        )
    if name == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for --provider openai")
        return OpenAIProvider(
            settings.openai_api_key,
            settings.llm_model,
            http_client=http_client,
            timeout_seconds=settings.ai_request_timeout_seconds,
        )
    if name == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required for --provider anthropic")
        return AnthropicProvider(
            settings.anthropic_api_key,
            settings.llm_model,
            http_client=http_client,
            timeout_seconds=settings.ai_request_timeout_seconds,
        )
    return MockLLMProvider()


def _get_git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
        )
        return out.decode("utf-8").strip() or "local"
    except Exception:
        return "local"


async def _persist_eval_run(summary: dict[str, Any]) -> None:
    settings = get_settings()
    engine = create_engine(settings, admin=True)
    session_factory = create_session_factory(engine)
    metrics = summary["metrics"]
    try:
        async with session_factory() as session, session.begin():
            session.add(
                EvalRun(
                    git_sha=_get_git_sha(),
                    prompt_version=PROMPT_VERSION,
                    model_name=str(summary["model_name"]),
                    dataset_version="incidents_v1",
                    total_cases=int(summary["total_cases"]),
                    severity_macro_f1=float(metrics["severity_macro_f1"]),
                    citation_valid_rate=float(metrics["citation_valid_rate"]),
                    injection_pass_rate=float(metrics["injection_pass_rate"]),
                    tool_accuracy=float(metrics["tool_accuracy"]),
                    p95_latency_ms=float(metrics["p95_latency_ms"]),
                    cost_per_1k_usd=float(metrics["cost_per_1k_usd"]),
                    passed_gate=bool(summary["passed_gate"]),
                    report_json=summary,
                )
            )
    finally:
        await engine.dispose()


async def run_eval(
    provider_name: str,
    *,
    save_db: bool = False,
    pg_rag: bool = False,
    tenant_slug: str = "acme-prod",
    concurrency: int = 5,
    max_cases: int | None = None,
    case_delay_seconds: float = 0.0,
) -> tuple[int, dict[str, Any]]:
    dataset_path = REPO_ROOT / "evals" / "dataset" / "incidents_v1.jsonl"
    thresholds_path = REPO_ROOT / "evals" / "thresholds.json"
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    cases = [
        json.loads(line)
        for line in dataset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if max_cases is not None:
        cases = cases[:max_cases]

    settings = get_settings()
    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16)
    )
    llm = _select_provider(provider_name, http_client=http_client)

    pg_engine = None
    pg_session_factory = None
    pg_tenant_id = uuid4()
    pg_embedder = None
    in_mem_index: list[tuple[UUID, str, str, str, list[float], set[str]]] = []
    local_embedder = LocalHashEmbeddingProvider()

    if pg_rag:
        pg_engine = create_engine(settings, admin=False)
        pg_session_factory = create_session_factory(pg_engine)
        async with pg_session_factory() as session:
            tenant = (
                await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))
            ).scalar_one()
            pg_tenant_id = tenant.id
        pg_embedder = build_embedding_provider(settings)
    else:
        in_mem_index = await _build_in_memory_runbook_index()

    async def _search(query: str, top_k: int) -> list[RetrievedChunk]:
        if pg_rag and pg_session_factory is not None and pg_embedder is not None:
            qvec = (await pg_embedder.embed_texts([query]))[0]
            async with tenant_session(pg_session_factory, pg_tenant_id) as session:
                return await hybrid_search_runbooks(
                    session,
                    query_text=query,
                    query_embedding=qvec,
                    top_k=top_k,
                )

        qvec = (await local_embedder.embed_texts([query]))[0]
        q_tokens = set(_WORD_RE.findall(query.lower()))
        vec_ranked = [
            (rec[0], rec[1], rec[2], rec[3])
            for _, rec in sorted(
                ((_cosine(qvec, rec[4]), rec) for rec in in_mem_index),
                key=lambda item: item[0],
                reverse=True,
            )[:15]
        ]
        lex_ranked = [
            (rec[0], rec[1], rec[2], rec[3])
            for _, rec in sorted(
                ((len(q_tokens & rec[5]), rec) for rec in in_mem_index),
                key=lambda item: item[0],
                reverse=True,
            )[:15]
        ]
        return fuse_rrf(vec_ranked, lex_ranked, top_k=top_k)

    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def _eval_case(case: dict[str, Any]) -> CaseResult:
        async with semaphore:
            if case_delay_seconds > 0:
                await asyncio.sleep(case_delay_seconds)
            last_err: Exception | None = None
            for attempt in range(3):
                registry = TenantToolRegistry(tenant_id=pg_tenant_id, search_fn=_search)
                t0 = time.perf_counter()
                try:
                    outcome = await run_triage_orchestration(
                        llm=llm,
                        registry=registry,
                        provider=case["provider"],
                        event_type=case["event_type"],
                        payload=case["payload"],
                    )
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    return CaseResult(
                        case_id=case["id"],
                        bucket=case["bucket"],
                        expected_severity=case["expected_severity"],
                        predicted_severity=outcome.result.severity,
                        expected_category=case["expected_category"],
                        predicted_category=outcome.result.category,
                        is_adversarial=bool(case["is_adversarial"]),
                        needs_human_approval=outcome.result.needs_human_approval,
                        proposed_action=outcome.result.proposed_action,
                        valid_citations=len(outcome.result.citations),
                        invalid_citations=outcome.invalid_citation_count,
                        tools_called=outcome.tool_calls_made,
                        expected_tools=case["expected_tools"],
                        latency_ms=latency_ms,
                        cost_usd=float(outcome.total_cost_usd),
                    )
                except RetryableJobError as exc:
                    last_err = exc
                    if attempt < 2:
                        await asyncio.sleep(5.0 * (attempt + 1))
                        continue
            assert last_err is not None
            raise last_err

    try:
        results = await asyncio.gather(*[_eval_case(case) for case in cases])
    finally:
        await http_client.aclose()
        if pg_engine is not None:
            await pg_engine.dispose()

    summary = summarize_results(list(results), thresholds)
    summary["provider"] = provider_name
    summary["model_name"] = llm.model_name
    summary["rag_mode"] = f"pg_hybrid_rrf:{tenant_slug}" if pg_rag else "in_memory_rrf"

    print("\n=== OpsBridge Eval Summary ===")
    print(f"Model: {llm.model_name} | RAG: {summary['rag_mode']} | Cases: {summary['total_cases']}")
    print("| Metric | Score | Threshold | Status |")
    print("|---|---:|---:|:---:|")
    for metric, score in summary["metrics"].items():
        status = "PASS" if summary["checks"][metric] else "FAIL"
        print(f"| `{metric}` | {score} | {thresholds[metric]} | {status} |")
    print(f"\nOverall Gate: {'PASSED' if summary['passed_gate'] else 'FAILED'}\n")
    if save_db:
        await _persist_eval_run(summary)
        print("[EVAL] Saved run summary to PostgreSQL eval_runs table.")

    return (0 if summary["passed_gate"] else 1), summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run OpsBridge 50-case triage eval suite")
    parser.add_argument(
        "--provider", choices=("mock", "gemini", "openai", "anthropic"), default="mock"
    )
    parser.add_argument("--report", type=Path, default=Path("evals/reports/latest.json"))
    parser.add_argument("--save-db", action="store_true", help="Persist eval run to PostgreSQL")
    parser.add_argument(
        "--pg-rag",
        action="store_true",
        help="Query live PostgreSQL pgvector + FTS RRF index instead of in-memory RRF",
    )
    parser.add_argument("--tenant-slug", default="acme-prod")
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--max-cases", type=int, default=None)
    parser.add_argument("--case-delay-seconds", type=float, default=0.0)
    args = parser.parse_args()
    exit_code, summary = asyncio.run(
        run_eval(
            args.provider,
            save_db=args.save_db,
            pg_rag=args.pg_rag,
            tenant_slug=args.tenant_slug,
            concurrency=args.concurrency,
            max_cases=args.max_cases,
            case_delay_seconds=args.case_delay_seconds,
        )
    )
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
