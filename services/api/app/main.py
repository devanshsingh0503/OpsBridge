"""FastAPI application entrypoint for OpsBridge ingestion & control plane API."""

import hmac
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis
from sqlalchemy import text

from app.api.v1 import auth, dlq, evals, incidents, runbooks, traces, webhooks
from app.api.v1 import settings as settings_api
from app.metrics import QUEUE_DEPTH_GAUGE
from opsbridge_shared.config import get_settings
from opsbridge_shared.db import create_engine, create_session_factory
from opsbridge_shared.logging import configure_logging, get_logger
from opsbridge_shared.telemetry import parse_traceparent

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.validate_runtime_security()
    configure_logging("opsbridge-api", settings.log_level)

    engine = create_engine(settings, admin=False)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)

    logger.info("api_starting", environment=settings.environment)
    try:
        yield
    finally:
        await app.state.redis.aclose()
        await engine.dispose()
        logger.info("api_stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="OpsBridge API",
        version="0.1.0",
        description="Multi-Tenant AI Integration, Triage & Reliability Engine",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-CSRF-Token", "X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("x-request-id") or str(uuid4())
        tp = parse_traceparent(request.headers.get("traceparent"))
        structlog.contextvars.clear_contextvars()
        ctx_vars: dict[str, str] = {"service": "opsbridge-api", "request_id": req_id}
        if tp is not None:
            ctx_vars["otel_trace_id"] = tp.trace_id_hex
        structlog.contextvars.bind_contextvars(**ctx_vars)
        response = await call_next(request)
        response.headers["x-request-id"] = req_id
        if tp is not None:
            response.headers["traceparent"] = (
                f"00-{tp.trace_id_hex}-{tp.parent_span_id_hex}-{tp.trace_flags}"
            )
        return response

    @app.get("/", tags=["ops"], include_in_schema=False)
    async def root() -> dict[str, str]:
        return {"service": "opsbridge-api", "status": "ok"}

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["ops"])
    async def ready(request: Request) -> JSONResponse:
        db_ok = False
        redis_ok = False
        try:
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
            db_ok = True
        except Exception as exc:
            logger.error("readiness_db_failed", error=str(exc))
        try:
            redis_ok = bool(await request.app.state.redis.ping())
        except Exception as exc:
            logger.error("readiness_redis_failed", error=str(exc))

        all_ok = db_ok and redis_ok
        code = status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE
        return JSONResponse(
            status_code=code,
            content={"ready": all_ok, "postgres": db_ok, "redis": redis_ok},
        )

    @app.get("/metrics", tags=["ops"])
    async def metrics(request: Request) -> Response:
        if settings.metrics_auth_token:
            auth_hdr = request.headers.get("authorization", "")
            token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not token or not hmac.compare_digest(token, settings.metrics_auth_token):
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": "Invalid metrics bearer token"},
                )
        try:
            depth = await request.app.state.redis.xlen(settings.stream_name)
            QUEUE_DEPTH_GAUGE.set(depth)
        except Exception:
            pass
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.include_router(webhooks.router)
    app.include_router(auth.router)
    app.include_router(incidents.router)
    app.include_router(dlq.router)
    app.include_router(traces.router)
    app.include_router(evals.router)
    app.include_router(runbooks.router)
    app.include_router(settings_api.router)
    return app


app = create_app()
