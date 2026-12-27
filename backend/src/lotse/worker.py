"""Worker entry point: `python -m lotse.worker --log-config backend/logging.json`.

Claims jobs from the queue (core/jobs.py) and runs their handlers (spec section 8):

- At most `worker_concurrency` jobs at once; each attempt is cancelled after its kind's
  timeout and retried with backoff.
- While a job runs, its lease is extended every third of the lease. If another worker took
  the job over, the handler is cancelled and its result is never recorded.
- A handler gets a JobContext whose sessions are bound to the job's tenant, so it sees that
  tenant's rows and no other.
- SIGTERM or SIGINT stops claiming; running jobs finish, then the process exits. A job cut
  off by a hard kill is claimed again when its lease expires: handlers are idempotent.
"""

import argparse
import asyncio
import contextlib
import json
import logging
import logging.config
import os
import signal
import socket
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, spans, storage, traces, tracing
from lotse.core.jobs import LEASE, HandlerSpec, Job, JobContext, JobQueue
from lotse.llm.embeddings import open_embeddings
from lotse.modules.ingestion import pipeline as ingestion
from lotse.settings import Settings, get_settings

log = logging.getLogger("lotse.worker")


@asynccontextmanager
async def handlers_for(settings: Settings) -> AsyncIterator[Mapping[str, HandlerSpec]]:
    """Job kinds and their handlers, with the clients they share. Each slice that adds a
    job kind registers it here."""
    objects = storage.ObjectStore(storage.create_client(settings), settings.s3_bucket)
    async with open_embeddings(settings) as embeddings:
        yield {ingestion.INGEST_JOB: ingestion.handler(objects, embeddings)}


class UnknownJobKind(Exception):
    """No handler for this kind in this build: retried, then dead, which raises an alert."""


class Worker:
    def __init__(
        self,
        queue: JobQueue,
        sessions: async_sessionmaker[AsyncSession],
        handlers: Mapping[str, HandlerSpec],
        *,
        concurrency: int = 4,
        poll_interval: float = 1.0,
        heartbeat_every: timedelta = LEASE / 3,
    ) -> None:
        self._queue = queue
        self._sessions = sessions
        self._handlers = handlers
        self._slots = asyncio.Semaphore(concurrency)
        self._poll_interval = poll_interval
        self._heartbeat_every = heartbeat_every.total_seconds()
        self._running: set[asyncio.Task[None]] = set()

    async def run(self, stop: asyncio.Event) -> None:
        """Claim and run jobs until `stop` is set, then wait for the running ones."""
        log.info("worker started", extra={"worker_id": self._queue.worker_id})
        while not stop.is_set():
            await self._slots.acquire()
            if stop.is_set():
                self._slots.release()
                break
            try:
                job = await self._queue.claim()
            except Exception:
                # The database may be restarting. Nothing was claimed; try again shortly.
                log.exception("job claim failed", extra={"worker_id": self._queue.worker_id})
                job = None
            if job is None:
                self._slots.release()
                await _wait(stop, self._poll_interval)
                continue
            task = asyncio.create_task(self._run_one(job))
            self._running.add(task)
            task.add_done_callback(self._running.discard)
        if self._running:
            log.info("worker draining", extra={"running": len(self._running)})
            await asyncio.gather(*self._running, return_exceptions=True)
        log.info("worker stopped", extra={"worker_id": self._queue.worker_id})

    async def _run_one(self, job: Job) -> None:
        fields = {
            "job_id": str(job.id),
            "tenant_id": str(job.tenant_id),
            "kind": job.kind,
            "attempt": job.attempts,
        }
        attributes: spans.Attributes = {
            tracing.TENANT_ID: str(job.tenant_id),
            tracing.JOB_ID: str(job.id),
            tracing.JOB_KIND: job.kind,
            tracing.JOB_ATTEMPT: job.attempts,
        }
        try:
            # The enqueuer's trace goes on here; the handler task inherits the span.
            with spans.span(
                "job.run", attributes, parent=spans.parent_from(job.traceparent)
            ) as job_span:
                handler = asyncio.create_task(self._handle(job))
                heartbeat = asyncio.create_task(self._keep_lease(job, handler))
                try:
                    await handler
                except asyncio.CancelledError:
                    if not heartbeat.done() or heartbeat.result() is not False:
                        raise
                    job_span.set_attribute(tracing.OUTCOME, "lease_lost")
                    log.warning("job lease lost, attempt abandoned", extra=fields)
                    return
                except Exception as error:
                    spans.record_error(job_span, error)
                    status = await self._queue.fail(job, error)
                    job_span.set_attribute(tracing.OUTCOME, status or "lease_lost")
                    log.warning(
                        "job failed",
                        extra={**fields, "error": type(error).__name__, "status": status},
                    )
                    return
                finally:
                    heartbeat.cancel()
                if await self._queue.complete(job):
                    job_span.set_attribute(tracing.OUTCOME, "done")
                    log.info("job done", extra=fields)
                else:
                    job_span.set_attribute(tracing.OUTCOME, "lease_lost")
                    log.warning("job lease lost, result discarded", extra=fields)
        except Exception:
            # Recording the outcome failed. The lease expires and the job runs again.
            log.exception("job outcome not recorded", extra=fields)
        finally:
            self._slots.release()

    async def _handle(self, job: Job) -> None:
        spec = self._handlers.get(job.kind)
        if spec is None:
            raise UnknownJobKind(job.kind)
        async with asyncio.timeout(spec.timeout.total_seconds()):
            await spec.run(JobContext(job, self._sessions))

    async def _keep_lease(self, job: Job, handler: asyncio.Task[None]) -> bool:
        """Extend the lease until the handler ends. Returns False after cancelling the
        handler because another worker holds the job now."""
        while True:
            await asyncio.sleep(self._heartbeat_every)
            try:
                held = await self._queue.heartbeat(job)
            except Exception:
                log.exception("job heartbeat failed", extra={"job_id": str(job.id)})
                continue
            if not held:
                handler.cancel()
                return False


async def _wait(stop: asyncio.Event, seconds: float) -> None:
    """Sleep up to `seconds`, waking at once when `stop` is set."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


def worker_id() -> str:
    """Host name and process id: the pod name in the cluster, unique per process."""
    return f"{socket.gethostname()}-{os.getpid()}"


async def serve(settings: Settings, handlers: Mapping[str, HandlerSpec] | None = None) -> None:
    """Run a worker until SIGTERM or SIGINT, then drain and close connections. Without
    `handlers`, the ones of this build (`handlers_for`)."""
    if handlers is None:
        async with handlers_for(settings) as built:
            await serve(settings, built)
        return
    provider = tracing.configure(settings, "lotse-worker")
    traces.SPAN_BUFFER.install(provider)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        loop.add_signal_handler(sig, stop.set)
    engine = db.create_engine(settings.database_url)
    platform = await db.PlatformDB.connect(settings.platform_database_url)
    sessions = db.create_session_factory(engine)
    writer_stop = asyncio.Event()
    writer = asyncio.create_task(traces.TraceWriter(sessions).run(writer_stop))
    try:
        worker = Worker(
            JobQueue(platform, worker_id()),
            sessions,
            handlers,
            concurrency=settings.worker_concurrency,
        )
        await worker.run(stop)
    finally:
        writer_stop.set()
        await writer  # the last jobs' spans, before the database closes
        for sig in signals:
            loop.remove_signal_handler(sig)
        await platform.close()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.worker")
    parser.add_argument("--log-config", type=Path, help="logging dictConfig as JSON")
    args = parser.parse_args()
    if args.log_config:
        logging.config.dictConfig(json.loads(args.log_config.read_text()))
    asyncio.run(serve(get_settings()))


if __name__ == "__main__":
    main()
