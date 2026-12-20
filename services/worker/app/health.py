"""Lightweight async HTTP probe & Prometheus metrics endpoint for the OpsBridge worker."""

import asyncio
import json
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from opsbridge_shared.logging import get_logger

logger = get_logger(__name__)


def _format_http_response(
    status_code: int,
    reason: str,
    body: bytes,
    content_type: str,
) -> bytes:
    header = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    return header + body


async def handle_worker_http_request(
    method: str,
    path: str,
    *,
    stop_event: asyncio.Event,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
) -> bytes:
    """Dispatch /health, /ready, and /metrics requests for worker orchestration probes."""
    clean_path = path.split("?", 1)[0]
    if method not in ("GET", "HEAD"):
        body = json.dumps({"detail": "Method not allowed"}).encode("utf-8")
        return _format_http_response(405, "Method Not Allowed", body, "application/json")

    if clean_path == "/health":
        if stop_event.is_set():
            body = json.dumps({"status": "shutting_down"}).encode("utf-8")
            return _format_http_response(503, "Service Unavailable", body, "application/json")
        body = json.dumps({"status": "ok"}).encode("utf-8")
        return _format_http_response(200, "OK", body, "application/json")

    if clean_path == "/ready":
        db_ok = False
        redis_ok = False
        try:
            async with asyncio.timeout(2.0), session_factory() as session:
                await session.execute(text("SELECT 1"))
            db_ok = True
        except Exception as exc:
            logger.warning("worker_readiness_db_failed", error=str(exc))

        try:
            async with asyncio.timeout(2.0):
                redis_ok = bool(await redis_client.ping())
        except Exception as exc:
            logger.warning("worker_readiness_redis_failed", error=str(exc))

        ready = db_ok and redis_ok and not stop_event.is_set()
        payload: dict[str, Any] = {
            "ready": ready,
            "postgres": db_ok,
            "redis": redis_ok,
            "shutting_down": stop_event.is_set(),
        }
        body = json.dumps(payload).encode("utf-8")
        if ready:
            return _format_http_response(200, "OK", body, "application/json")
        return _format_http_response(503, "Service Unavailable", body, "application/json")

    if clean_path == "/metrics":
        metrics_bytes = generate_latest()
        return _format_http_response(200, "OK", metrics_bytes, CONTENT_TYPE_LATEST)

    body = json.dumps({"detail": "Not found"}).encode("utf-8")
    return _format_http_response(404, "Not Found", body, "application/json")


async def start_worker_http_server(
    *,
    host: str = "0.0.0.0",
    port: int,
    stop_event: asyncio.Event,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
) -> asyncio.Server:
    """Start background TCP/HTTP probe & Prometheus server for Kubernetes/Docker healthchecks."""

    async def _client_connected(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            parts = raw_line.decode("ascii", errors="replace").strip().split()
            method = parts[0].upper() if len(parts) >= 1 else "GET"
            path = parts[1] if len(parts) >= 2 else "/health"
            # Drain remaining request headers cleanly up to CRLF.
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
            resp = await handle_worker_http_request(
                method,
                path,
                stop_event=stop_event,
                session_factory=session_factory,
                redis_client=redis_client,
            )
            writer.write(resp)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(_client_connected, host=host, port=port)
    logger.info("worker_http_probe_listening", host=host, port=port)
    return server
