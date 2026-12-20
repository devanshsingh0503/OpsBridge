"""Async OpsBridge worker runner with bounded concurrency, health/metrics, and drain."""

import asyncio
import contextlib
import os
import signal
import socket
import time
from typing import Any

import httpx
import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.handlers.triage_handler import handle_job
from app.health import start_worker_http_server
from app.metrics import (
    WORKER_IN_FLIGHT_JOBS,
    WORKER_JOB_DURATION_SECONDS,
    WORKER_JOBS_PROCESSED_TOTAL,
)
from app.reliability.dlq import send_to_dlq
from app.reliability.outbox_sweeper import sweep_pending_outbox
from app.reliability.retention import prune_expired_records
from app.reliability.retry import compute_backoff_seconds, is_permanent_error
from app.reliability.streams import (
    claim_stale_messages_cursor,
    ensure_consumer_group,
    promote_due_retries,
    schedule_retry,
)
from opsbridge_shared.config import Settings, get_settings
from opsbridge_shared.db import create_engine, create_session_factory
from opsbridge_shared.logging import configure_logging, get_logger
from opsbridge_shared.schemas import JobEnvelope

logger = get_logger(__name__)


async def _process_stream_message(
    *,
    message_id: str,
    fields: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    raw_envelope = fields.get("envelope")
    if not raw_envelope:
        logger.error("malformed_stream_message_missing_envelope", message_id=message_id)
        await redis_client.xack(settings.stream_name, settings.consumer_group, message_id)
        return

    try:
        envelope = JobEnvelope.model_validate_json(raw_envelope)
    except Exception as exc:
        logger.error("invalid_job_envelope_dropping", message_id=message_id, error=str(exc))
        await redis_client.xack(settings.stream_name, settings.consumer_group, message_id)
        return

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        service="opsbridge-worker",
        trace_id=str(envelope.trace_id),
        tenant_id=str(envelope.tenant_id),
        webhook_id=str(envelope.webhook_id),
    )

    t0 = time.perf_counter()
    try:
        outcome = await handle_job(
            session_factory=session_factory,
            envelope=envelope,
            http_client=http_client,
        )
        await redis_client.xack(settings.stream_name, settings.consumer_group, message_id)
        WORKER_JOBS_PROCESSED_TOTAL.labels(provider=envelope.provider, outcome=outcome).inc()
    except Exception as exc:
        next_attempt = envelope.attempt + 1
        if is_permanent_error(exc) or next_attempt >= settings.max_job_attempts:
            await send_to_dlq(
                session_factory=session_factory,
                redis_client=redis_client,
                settings=settings,
                envelope=envelope,
                exc=exc,
                attempts=next_attempt,
            )
            await redis_client.xack(settings.stream_name, settings.consumer_group, message_id)
            WORKER_JOBS_PROCESSED_TOTAL.labels(provider=envelope.provider, outcome="dlq").inc()
        else:
            delay = compute_backoff_seconds(
                envelope.attempt,
                base_seconds=settings.retry_base_seconds,
                max_seconds=settings.retry_max_seconds,
            )
            retry_envelope = envelope.model_copy(update={"attempt": next_attempt})
            await schedule_retry(
                redis_client,
                settings.retry_zset_key,
                retry_envelope.model_dump_json(),
                delay,
            )
            await redis_client.xack(settings.stream_name, settings.consumer_group, message_id)
            WORKER_JOBS_PROCESSED_TOTAL.labels(provider=envelope.provider, outcome="retry").inc()
            logger.warning(
                "job_scheduled_for_retry",
                attempt=next_attempt,
                delay_seconds=round(delay, 2),
                error=str(exc),
            )
    finally:
        WORKER_JOB_DURATION_SECONDS.labels(provider=envelope.provider).observe(
            time.perf_counter() - t0
        )


def _spawn_job_task(
    *,
    semaphore: asyncio.Semaphore,
    in_flight: set[asyncio.Task[None]],
    message_id: str,
    fields: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None,
) -> None:
    """Spawn a bounded concurrent task tracked in `in_flight` for graceful shutdown."""

    async def _run() -> None:
        async with semaphore:
            WORKER_IN_FLIGHT_JOBS.inc()
            try:
                await _process_stream_message(
                    message_id=message_id,
                    fields=fields,
                    session_factory=session_factory,
                    redis_client=redis_client,
                    settings=settings,
                    http_client=http_client,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "unhandled_worker_task_failure",
                    message_id=message_id,
                    error=str(exc),
                )
            finally:
                WORKER_IN_FLIGHT_JOBS.dec()

    task = asyncio.create_task(_run(), name=f"job-{message_id}")
    in_flight.add(task)
    task.add_done_callback(in_flight.discard)


async def drain_in_flight(in_flight: set[asyncio.Task[None]], *, timeout_seconds: float) -> None:
    """Wait for active job tasks to finish cleanly on shutdown before cancelling stragglers."""
    if not in_flight:
        return
    pending_snapshot = list(in_flight)
    logger.info("worker_draining_in_flight_jobs", count=len(pending_snapshot))
    _, still_pending = await asyncio.wait(pending_snapshot, timeout=timeout_seconds)
    if still_pending:
        logger.warning("worker_cancelling_timed_out_jobs", count=len(still_pending))
        for task in still_pending:
            task.cancel()
        await asyncio.gather(*still_pending, return_exceptions=True)


async def _consumer_loop(
    stop_event: asyncio.Event,
    consumer_name: str,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    *,
    semaphore: asyncio.Semaphore,
    in_flight: set[asyncio.Task[None]],
    http_client: httpx.AsyncClient | None = None,
) -> None:
    max_conc = max(1, settings.worker_concurrency)
    reconnect_backoff = 1.0

    while not stop_event.is_set():
        if len(in_flight) >= max_conc:
            # Backpressure: wait for a slot before pulling more entries into Redis PEL.
            await asyncio.wait(
                list(in_flight),
                return_when=asyncio.FIRST_COMPLETED,
                timeout=0.5,
            )
            continue

        free_slots = max(1, max_conc - len(in_flight))
        read_count = min(max(1, settings.worker_batch_size), free_slots)

        try:
            entries: Any = await redis_client.xreadgroup(
                groupname=settings.consumer_group,
                consumername=consumer_name,
                streams={settings.stream_name: ">"},
                count=read_count,
                block=settings.worker_block_ms,
            )
            reconnect_backoff = 1.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("worker_consumer_read_error", error=str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=reconnect_backoff)
            reconnect_backoff = min(reconnect_backoff * 2.0, 10.0)
            continue

        if not entries:
            continue
        stream_batches = entries.items() if isinstance(entries, dict) else entries
        for _, messages in stream_batches:
            for msg_id, fields in messages:
                _spawn_job_task(
                    semaphore=semaphore,
                    in_flight=in_flight,
                    message_id=str(msg_id),
                    fields=dict(fields),
                    session_factory=session_factory,
                    redis_client=redis_client,
                    settings=settings,
                    http_client=http_client,
                )


async def _maintenance_loop(
    stop_event: asyncio.Event,
    consumer_name: str,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    settings: Settings,
    *,
    semaphore: asyncio.Semaphore,
    in_flight: set[asyncio.Task[None]],
    http_client: httpx.AsyncClient | None = None,
) -> None:
    last_sweep = 0.0
    last_claim = 0.0
    loop = asyncio.get_running_loop()
    last_retention = loop.time()
    claim_cursor = "0-0"

    while not stop_event.is_set():
        try:
            moved = await promote_due_retries(
                redis_client, settings.retry_zset_key, settings.stream_name
            )
            if moved:
                logger.info("retries_promoted", count=moved)

            now = loop.time()
            if now - last_sweep >= settings.outbox_sweep_interval_seconds:
                await sweep_pending_outbox(
                    session_factory=session_factory,
                    redis_client=redis_client,
                    settings=settings,
                )
                last_sweep = now

            if now - last_claim >= 30.0:
                next_cursor, reclaimed = await claim_stale_messages_cursor(
                    redis_client,
                    settings.stream_name,
                    settings.consumer_group,
                    consumer_name,
                    min_idle_ms=settings.claim_idle_ms,
                    start_id=claim_cursor,
                )
                claim_cursor = next_cursor or "0-0"
                for msg_id, fields in reclaimed:
                    logger.warning("reclaimed_stale_message", message_id=msg_id)
                    _spawn_job_task(
                        semaphore=semaphore,
                        in_flight=in_flight,
                        message_id=str(msg_id),
                        fields=dict(fields) if isinstance(fields, dict) else {},
                        session_factory=session_factory,
                        redis_client=redis_client,
                        settings=settings,
                        http_client=http_client,
                    )
                last_claim = now

            if now - last_retention >= settings.retention_sweep_interval_seconds:
                await prune_expired_records(session_factory=session_factory, settings=settings)
                last_retention = now
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("worker_maintenance_error", error=str(exc))

        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=1.0)


async def run_worker() -> None:
    settings = get_settings()
    settings.validate_runtime_security()
    configure_logging("opsbridge-worker", settings.log_level)

    engine = create_engine(settings, admin=False)
    session_factory = create_session_factory(engine)
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=64, max_keepalive_connections=20)
    )
    consumer_name = f"{socket.gethostname()}-{os.getpid()}"

    await ensure_consumer_group(redis_client, settings.stream_name, settings.consumer_group)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows event loop does not implement add_signal_handler.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    http_server: asyncio.Server | None = None
    if settings.worker_health_port > 0:
        http_server = await start_worker_http_server(
            port=settings.worker_health_port,
            stop_event=stop_event,
            session_factory=session_factory,
            redis_client=redis_client,
        )

    semaphore = asyncio.Semaphore(max(1, settings.worker_concurrency))
    in_flight: set[asyncio.Task[None]] = set()

    logger.info(
        "worker_started",
        consumer=consumer_name,
        stream=settings.stream_name,
        concurrency=max(1, settings.worker_concurrency),
        health_port=settings.worker_health_port,
    )
    try:
        await asyncio.gather(
            _consumer_loop(
                stop_event,
                consumer_name,
                session_factory,
                redis_client,
                settings,
                semaphore=semaphore,
                in_flight=in_flight,
                http_client=http_client,
            ),
            _maintenance_loop(
                stop_event,
                consumer_name,
                session_factory,
                redis_client,
                settings,
                semaphore=semaphore,
                in_flight=in_flight,
                http_client=http_client,
            ),
        )
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        stop_event.set()
        await drain_in_flight(
            in_flight, timeout_seconds=float(settings.worker_shutdown_timeout_seconds)
        )
        if http_server is not None:
            http_server.close()
            await http_server.wait_closed()
        await http_client.aclose()
        await redis_client.aclose()
        await engine.dispose()
        logger.info("worker_stopped", consumer=consumer_name)


if __name__ == "__main__":
    asyncio.run(run_worker())
