"""The worker against Postgres, with handlers defined by the tests."""

import asyncio
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import asyncpg
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse import worker as worker_module
from lotse.core import db, spans, tracing
from lotse.core.jobs import LEASE, HandlerSpec, JobContext, JobQueue, NonRetryable, enqueue
from lotse.settings import Settings
from lotse.worker import Worker

from ..conftest import World

KIND = "test_job"


@pytest.fixture
async def platform(settings: Settings, database: str) -> AsyncIterator[db.PlatformDB]:
    platform_db = await db.PlatformDB.connect(settings.platform_database_url)
    yield platform_db
    await platform_db.close()


async def add_job(
    sessions: async_sessionmaker[AsyncSession], world: World, kind: str = KIND
) -> UUID:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        return await enqueue(session, kind, {"n": 1})


def handlers(
    run: Callable[[JobContext], Awaitable[None]], timeout: float = 5.0
) -> dict[str, HandlerSpec]:
    return {KIND: HandlerSpec(run, timedelta(seconds=timeout))}


class Running:
    """A started worker that is stopped and drained at the end of the test."""

    def __init__(self, worker: Worker) -> None:
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(worker.run(self.stop))

    async def finish(self) -> None:
        self.stop.set()
        await asyncio.wait_for(self.task, timeout=10)


@pytest.fixture
async def start(
    platform: db.PlatformDB, sessions: async_sessionmaker[AsyncSession]
) -> AsyncIterator[Callable[..., Running]]:
    started: list[Running] = []

    def _start(
        specs: dict[str, HandlerSpec],
        concurrency: int = 4,
        heartbeat_every: timedelta = LEASE / 3,
    ) -> Running:
        worker = Worker(
            JobQueue(platform, "worker-test"),
            sessions,
            specs,
            concurrency=concurrency,
            poll_interval=0.05,
            heartbeat_every=heartbeat_every,
        )
        running = Running(worker)
        started.append(running)
        return running

    yield _start
    for running in started:
        if not running.task.done():
            await running.finish()


async def wait_for_status(
    admin: asyncpg.Connection, job_id: UUID, status: str, attempts: int | None = None
) -> asyncpg.Record:
    """Poll until the job has `status` (and `attempts`, when given). Fails after 10 s."""
    row = None
    for _ in range(200):
        row = await admin.fetchrow(
            "SELECT status, attempts, last_error, locked_by, run_after - now() AS wait "
            "FROM jobs WHERE id = $1",
            job_id,
        )
        if row["status"] == status and attempts in (None, row["attempts"]):
            return row
        await asyncio.sleep(0.05)
    raise AssertionError(f"job never reached {status}/{attempts}: {dict(row or {})}")


async def test_a_job_runs_once_and_is_done(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    seen: list[JobContext] = []

    async def handler(ctx: JobContext) -> None:
        seen.append(ctx)

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    row = await wait_for_status(admin, job_id, "done")
    assert row["attempts"] == 1
    assert [(c.job.id, c.job.tenant_id, c.job.payload) for c in seen] == [
        (job_id, world.tenant_a, {"n": 1})
    ]


async def test_a_handler_sees_only_its_jobs_tenant_and_no_user(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    seen: dict[str, object] = {}

    async def handler(ctx: JobContext) -> None:
        async with ctx.tenant_session() as session:
            rows = await session.execute(text("SELECT DISTINCT tenant_id FROM memberships"))
            seen["tenants"] = [r.tenant_id for r in rows]
            seen["user"] = (await session.execute(text("SELECT app_user()"))).scalar_one()

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    await wait_for_status(admin, job_id, "done")
    assert seen == {"tenants": [world.tenant_a], "user": None}


async def test_a_handler_error_is_retried_after_a_backoff(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    async def handler(ctx: JobContext) -> None:
        raise ConnectionError("embedding endpoint down")

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    row = await wait_for_status(admin, job_id, "queued", attempts=1)
    assert row["last_error"] == "ConnectionError: embedding endpoint down"
    assert timedelta(seconds=7) < row["wait"] < timedelta(seconds=13)


async def test_a_non_retryable_error_fails_the_job(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    async def handler(ctx: JobContext) -> None:
        raise NonRetryable("encrypted PDF")

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    row = await wait_for_status(admin, job_id, "failed")
    assert row["last_error"] == "NonRetryable: encrypted PDF"


async def test_an_attempt_over_its_timeout_is_cancelled_and_retried(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    cancelled = asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    job_id = await add_job(sessions, world)
    start(handlers(handler, timeout=0.2))
    await asyncio.wait_for(cancelled.wait(), timeout=5)
    row = await wait_for_status(admin, job_id, "queued", attempts=1)
    assert row["last_error"].startswith("TimeoutError")


async def test_a_job_without_a_handler_is_retried(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    job_id = await add_job(sessions, world, kind="not_in_this_build")
    start({})
    row = await wait_for_status(admin, job_id, "queued", attempts=1)
    assert row["last_error"] == "UnknownJobKind: not_in_this_build"


async def test_no_more_jobs_run_at_once_than_the_concurrency(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    release = asyncio.Event()
    active, peak = 0, 0

    async def handler(ctx: JobContext) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await release.wait()
        active -= 1

    job_ids = [await add_job(sessions, world) for _ in range(3)]
    start(handlers(handler), concurrency=2)
    for _ in range(100):
        if active == 2:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    assert (active, peak) == (2, 2)
    release.set()
    for job_id in job_ids:
        await wait_for_status(admin, job_id, "done")
    assert peak == 2


async def test_stopping_lets_the_running_job_finish_and_claims_nothing_new(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        started.set()
        await release.wait()

    first = await add_job(sessions, world)
    # A free slot, so the loop itself must notice the stop and then wait for the job.
    running = start(handlers(handler), concurrency=2)
    await asyncio.wait_for(started.wait(), timeout=5)
    running.stop.set()
    second = await add_job(sessions, world)
    await asyncio.sleep(0.3)
    assert not running.task.done()
    release.set()
    await asyncio.wait_for(running.task, timeout=5)
    assert (await wait_for_status(admin, first, "done"))["attempts"] == 1
    assert (await wait_for_status(admin, second, "queued"))["attempts"] == 0


async def test_a_lost_lease_cancels_the_attempt_and_records_nothing(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
) -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    job_id = await add_job(sessions, world)
    # The attempt timeout is far away: only the heartbeat can cancel within the wait below.
    start(handlers(handler, timeout=60), heartbeat_every=timedelta(seconds=0.1))
    await asyncio.wait_for(started.wait(), timeout=5)
    # Another worker took the job over after this one's lease expired.
    await admin.execute("UPDATE jobs SET locked_by = 'worker-other' WHERE id = $1", job_id)
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    await asyncio.sleep(0.2)
    row = await admin.fetchrow("SELECT status, locked_by FROM jobs WHERE id = $1", job_id)
    assert dict(row) == {"status": "running", "locked_by": "worker-other"}


async def test_sigterm_lets_the_running_job_finish(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    settings: Settings,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        started.set()
        await release.wait()

    job_id = await add_job(sessions, world)
    serving = asyncio.create_task(worker_module.serve(settings, handlers(handler)))
    await asyncio.wait_for(started.wait(), timeout=10)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.sleep(0.3)
    assert not serving.done()
    release.set()
    await asyncio.wait_for(serving, timeout=10)
    assert (await wait_for_status(admin, job_id, "done"))["attempts"] == 1


# Traces


async def test_a_job_continues_the_trace_of_its_enqueuer(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
    exported_spans: InMemorySpanExporter,
) -> None:
    seen: list[str | None] = []

    async def handler(ctx: JobContext) -> None:
        seen.append(tracing.current_trace_id())

    with spans.span("request") as request:
        job_id = await add_job(sessions, world)
    start(handlers(handler))
    await wait_for_status(admin, job_id, "done")
    await wait_for_span(exported_spans, "job.run")

    trace_id = format(request.get_span_context().trace_id, "032x")
    assert await admin.fetchval("SELECT traceparent FROM jobs WHERE id = $1", job_id) == (
        f"00-{trace_id}-{request.get_span_context().span_id:016x}-"
        f"{request.get_span_context().trace_flags:02x}"
    )
    [job_span] = [s for s in exported_spans.get_finished_spans() if s.name == "job.run"]
    assert format(job_span.context.trace_id, "032x") == trace_id
    assert job_span.parent is not None
    assert job_span.parent.span_id == request.get_span_context().span_id
    assert seen == [trace_id]  # the handler runs inside the job's span
    assert dict(job_span.attributes or {}) == {
        tracing.TENANT_ID: str(world.tenant_a),
        tracing.JOB_ID: str(job_id),
        tracing.JOB_KIND: KIND,
        tracing.JOB_ATTEMPT: 1,
        tracing.OUTCOME: "done",
    }


async def test_a_job_enqueued_outside_a_trace_starts_its_own(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
    exported_spans: InMemorySpanExporter,
) -> None:
    async def handler(ctx: JobContext) -> None:
        pass

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    await wait_for_status(admin, job_id, "done")
    job_span = await wait_for_span(exported_spans, "job.run")
    assert await admin.fetchval("SELECT traceparent FROM jobs WHERE id = $1", job_id) is None
    assert job_span.parent is None


async def test_a_failed_job_marks_its_span_with_the_outcome_and_error_type_only(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    start: Callable[..., Running],
    exported_spans: InMemorySpanExporter,
) -> None:
    async def handler(ctx: JobContext) -> None:
        raise NonRetryable("file says: canary-content")

    job_id = await add_job(sessions, world)
    start(handlers(handler))
    await wait_for_status(admin, job_id, "failed")
    job_span = await wait_for_span(exported_spans, "job.run")
    assert job_span.attributes is not None
    assert job_span.attributes[tracing.OUTCOME] == "failed"
    assert job_span.status.status_code == StatusCode.ERROR
    assert job_span.status.description == "NonRetryable"
    assert "canary" not in job_span.to_json()


async def wait_for_span(exported: InMemorySpanExporter, name: str) -> ReadableSpan:
    """The finished span called `name`. A job's span ends just after its outcome is
    recorded, so poll briefly; fails after 5 s."""
    for _ in range(100):
        found = [s for s in exported.get_finished_spans() if s.name == name]
        if found:
            [span] = found
            return span
        await asyncio.sleep(0.05)
    raise AssertionError(f"no {name} span")
