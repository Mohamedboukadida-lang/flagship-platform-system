"""The job queue against Postgres: enqueue as lotse_app, claim and settle as lotse_platform."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.jobs import Job, JobQueue, NonRetryable, enqueue
from lotse.settings import Settings

from ..conftest import World


@pytest.fixture
async def platform(settings: Settings, database: str) -> AsyncIterator[db.PlatformDB]:
    platform_db = await db.PlatformDB.connect(settings.platform_database_url)
    yield platform_db
    await platform_db.close()


@pytest.fixture
def queue(platform: db.PlatformDB) -> JobQueue:
    return JobQueue(platform, "worker-1")


async def add_job(
    sessions: async_sessionmaker[AsyncSession],
    tenant: UUID,
    user: UUID,
    kind: str = "ingest_document",
    **payload: str,
) -> UUID:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        return await enqueue(session, kind, payload or {"document_id": "d-1"})


async def expire_lease(admin: asyncpg.Connection, job_id: UUID) -> None:
    await admin.execute(
        "UPDATE jobs SET locked_until = now() - interval '1 second' WHERE id = $1", job_id
    )


async def test_an_enqueued_job_is_claimed_with_its_tenant_and_payload(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue, world: World
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice, document_id="doc-7")
    job = await queue.claim()
    assert job == Job(job_id, world.tenant_a, "ingest_document", {"document_id": "doc-7"}, 1, 5)
    assert await queue.claim() is None


async def test_a_rolled_back_request_leaves_no_job(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue, world: World
) -> None:
    async def failing_request() -> None:
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await enqueue(session, "ingest_document", {"document_id": "d-1"})
            raise RuntimeError("request failed")

    with pytest.raises(RuntimeError, match="request failed"):
        await failing_request()
    assert await queue.claim() is None


async def test_enqueue_needs_a_tenant_context(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue
) -> None:
    with pytest.raises(DBAPIError):
        async with sessions() as session, session.begin():
            await enqueue(session, "ingest_document", {"document_id": "d-1"})
    assert await queue.claim() is None


async def test_a_delayed_job_waits(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue, world: World
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        await enqueue(session, "ingest_document", {"document_id": "d-1"}, delay=timedelta(hours=1))
    assert await queue.claim() is None


async def test_concurrent_workers_never_claim_the_same_job(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, world: World
) -> None:
    job_ids = {await add_job(sessions, world.tenant_a, world.alice) for _ in range(20)}
    pools = [await db.PlatformDB.connect(settings.platform_database_url) for _ in range(3)]
    try:
        queues = [JobQueue(pool, f"worker-{n}") for n, pool in enumerate(pools)]
        claims = await asyncio.gather(*(q.claim() for q in queues for _ in range(10)))
    finally:
        for pool in pools:
            await pool.close()
    claimed = [job.id for job in claims if job is not None]
    assert len(claimed) == len(job_ids)
    assert set(claimed) == job_ids


async def test_a_job_locked_by_another_claim_is_skipped(
    sessions: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    first = await add_job(sessions, world.tenant_a, world.alice)
    second = await add_job(sessions, world.tenant_a, world.alice)
    async with admin.transaction():
        await admin.execute("SELECT 1 FROM jobs WHERE id = $1 FOR UPDATE", first)
        job = await asyncio.wait_for(queue.claim(), timeout=5)
    assert job is not None
    assert job.id == second


async def test_an_expired_lease_is_claimed_again_and_fences_the_old_worker(
    sessions: async_sessionmaker[AsyncSession],
    platform: db.PlatformDB,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice)
    old, new = JobQueue(platform, "worker-old"), JobQueue(platform, "worker-new")
    stale = await old.claim()
    assert stale is not None
    assert await new.claim() is None
    await expire_lease(admin, job_id)

    taken = await new.claim()
    assert taken is not None
    assert (taken.id, taken.attempts) == (job_id, 2)
    assert not await old.heartbeat(stale)
    assert not await old.complete(stale)
    assert await old.fail(stale, RuntimeError("late")) is None
    assert await new.complete(taken)
    assert await admin.fetchval("SELECT status FROM jobs WHERE id = $1", job_id) == "done"


async def test_a_heartbeat_extends_the_lease(
    sessions: async_sessionmaker[AsyncSession],
    platform: db.PlatformDB,
    queue: JobQueue,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice)
    job = await queue.claim()
    assert job is not None
    await expire_lease(admin, job_id)
    assert await queue.heartbeat(job)
    assert await JobQueue(platform, "worker-2").claim() is None


async def test_a_failure_is_retried_after_a_backoff(
    sessions: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice)
    job = await queue.claim()
    assert job is not None
    assert await queue.fail(job, ConnectionError("embedding endpoint down")) == "queued"
    row = await admin.fetchrow(
        "SELECT status, locked_by, last_error, run_after - now() AS wait FROM jobs WHERE id = $1",
        job_id,
    )
    assert row["locked_by"] is None
    assert row["last_error"] == "ConnectionError: embedding endpoint down"
    assert timedelta(seconds=7) < row["wait"] < timedelta(seconds=13)
    assert await queue.claim() is None


async def test_the_last_failed_attempt_makes_the_job_dead(
    sessions: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice)
    for attempt in range(1, 6):
        await admin.execute("UPDATE jobs SET run_after = now() WHERE id = $1", job_id)
        job = await queue.claim()
        assert job is not None
        assert job.attempts == attempt
        status = await queue.fail(job, RuntimeError("still broken"))
    assert status == "dead"
    await admin.execute("UPDATE jobs SET run_after = now() WHERE id = $1", job_id)
    assert await queue.claim() is None


async def test_a_non_retryable_error_fails_the_job_at_once(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue, world: World
) -> None:
    await add_job(sessions, world.tenant_a, world.alice)
    job = await queue.claim()
    assert job is not None
    assert await queue.fail(job, NonRetryable("encrypted PDF")) == "failed"


async def test_a_lease_that_expires_on_the_last_attempt_is_not_run_again(
    sessions: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    world: World,
    admin: asyncpg.Connection,
) -> None:
    job_id = await add_job(sessions, world.tenant_a, world.alice)
    await admin.execute("UPDATE jobs SET max_attempts = 1 WHERE id = $1", job_id)
    assert await queue.claim() is not None
    await expire_lease(admin, job_id)
    assert await queue.claim() is None
    row = await admin.fetchrow("SELECT status, last_error FROM jobs WHERE id = $1", job_id)
    assert dict(row) == {"status": "dead", "last_error": "lease expired on the last attempt"}


async def test_a_tenant_with_running_jobs_waits_behind_an_idle_tenant(
    sessions: async_sessionmaker[AsyncSession], queue: JobQueue, world: World
) -> None:
    running = await add_job(sessions, world.tenant_a, world.alice)
    first = await queue.claim()
    assert first is not None
    assert first.id == running
    await add_job(sessions, world.tenant_a, world.alice)
    later = await add_job(sessions, world.tenant_b, world.bob)
    job = await queue.claim()
    assert job is not None
    assert job.id == later


@pytest.mark.parametrize(
    "payload",
    ['{"document_id": "%s"}' % ("x" * 3000), "[]"],
    ids=["too-large", "not-an-object"],
)
async def test_the_payload_must_be_a_small_object(
    admin: asyncpg.Connection, world: World, payload: str
) -> None:
    with pytest.raises(asyncpg.CheckViolationError, match="jobs_payload_check"):
        await admin.execute(
            "INSERT INTO jobs (id, tenant_id, kind, payload) "
            "VALUES (gen_random_uuid(), $1, 'ingest_document', $2)",
            world.tenant_a,
            payload,
        )
