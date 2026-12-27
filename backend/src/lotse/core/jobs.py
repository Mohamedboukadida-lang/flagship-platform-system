"""Background jobs in PostgreSQL (spec section 8).

Delivery is at least once, so every handler must be idempotent.

- `enqueue` runs inside the caller's tenant transaction: the job exists only if the data
  it refers to was committed, and row-level security pins it to the session's tenant.
- `JobQueue` is the worker's side. It reaches jobs of every tenant only through the
  SECURITY DEFINER functions of migration 0003, as lotse_platform. Each call carries the
  worker id, so a worker that lost its lease cannot settle a job another worker now holds.
"""

import json
import random
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core.db import PlatformDB, tenant_session_for
from lotse.core.ids import new_id
from lotse.core.spans import traceparent

LEASE = timedelta(minutes=5)
MAX_ERROR_CHARS = 2000

# Payload values are ids and small scalars. Content never goes into a job.
JobValue = str | int | bool | UUID


class NonRetryable(Exception):
    """Raised by a handler when retrying cannot help, such as a corrupt file."""


@dataclass(frozen=True, slots=True)
class Job:
    id: UUID
    tenant_id: UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    # The enqueuer's trace context: the job's spans continue that trace. None: a new one.
    traceparent: str | None = None


@dataclass(frozen=True, slots=True)
class JobContext:
    """What a handler gets: the job, and transactions bound to the job's tenant only."""

    job: Job
    _sessions: async_sessionmaker[AsyncSession]

    def tenant_session(self) -> AbstractAsyncContextManager[AsyncSession]:
        """One transaction in the job's tenant. Open several for long work, so no
        transaction stays open across a slow call such as an embedding request."""
        return tenant_session_for(self._sessions, self.job.tenant_id, None)


Handler = Callable[[JobContext], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class HandlerSpec:
    """A handler and how long one attempt may take before it is cancelled and retried."""

    run: Handler
    timeout: timedelta


def backoff(attempt: int, jitter: Callable[[float, float], float] = random.uniform) -> timedelta:
    """Delay before the next try after `attempt` failed: 10 s, 40 s, 160 s, 640 s, then
    40 minutes at most, each with 20 % jitter so failed jobs do not retry in step."""
    if attempt < 1:
        raise ValueError("attempt starts at 1")
    base = min(10 * 4 ** (attempt - 1), 2400)
    return timedelta(seconds=base * jitter(0.8, 1.2))


def encode_payload(payload: Mapping[str, JobValue]) -> str:
    """A flat JSON object of ids and scalars. Nested values are refused on purpose."""
    for key, value in payload.items():
        if not isinstance(key, str) or not isinstance(value, JobValue):
            raise TypeError(f"job payload {key!r}: ids and scalars only")
    return json.dumps({k: str(v) if isinstance(v, UUID) else v for k, v in payload.items()})


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: Mapping[str, JobValue],
    *,
    delay: timedelta = timedelta(0),
) -> UUID:
    """Add a job in the session's transaction, for the session's tenant. Returns its id.
    The job continues the current trace, if there is one."""
    job_id = new_id()
    await session.execute(
        text(
            "INSERT INTO jobs (id, tenant_id, kind, payload, run_after, traceparent) "
            "VALUES (:id, app_tenant(), :kind, CAST(:payload AS jsonb), "
            "now() + CAST(:delay AS interval), :traceparent)"
        ),
        {
            "id": job_id,
            "kind": kind,
            "payload": encode_payload(payload),
            "delay": delay,
            "traceparent": traceparent(),
        },
    )
    return job_id


class JobQueue:
    """The worker's view of the queue, as one worker id."""

    def __init__(self, db: PlatformDB, worker_id: str, *, lease: timedelta = LEASE) -> None:
        self._db = db
        self.worker_id = worker_id
        self._lease = lease.total_seconds()

    async def claim(self) -> Job | None:
        row = await self._db.fetchrow(
            "SELECT * FROM claim_job($1, $2)", self.worker_id, self._lease
        )
        if row is None:
            return None
        return Job(
            id=row["id"],
            tenant_id=row["tenant_id"],
            kind=row["kind"],
            payload=json.loads(row["payload"]),
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            traceparent=row["traceparent"],
        )

    async def heartbeat(self, job: Job) -> bool:
        """Extend the lease. False means another worker holds the job now: stop working on it."""
        return await self._flag(
            "SELECT extend_job_lease($1, $2, $3) AS ok", job.id, self.worker_id, self._lease
        )

    async def complete(self, job: Job) -> bool:
        """Mark done. False means the lease was lost and the result must be thrown away."""
        return await self._flag("SELECT complete_job($1, $2) AS ok", job.id, self.worker_id)

    async def fail(self, job: Job, error: BaseException) -> str | None:
        """Record a failure. Returns the new status (`queued` for a retry, `failed` for a
        NonRetryable error, `dead` after the last attempt), or None if the lease was lost."""
        retryable = not isinstance(error, NonRetryable)
        message = f"{type(error).__name__}: {error}"[:MAX_ERROR_CHARS]
        row = await self._db.fetchrow(
            "SELECT fail_job($1, $2, $3, $4, $5) AS status",
            job.id,
            self.worker_id,
            message,
            backoff(job.attempts).total_seconds(),
            retryable,
        )
        return None if row is None else row["status"]

    async def _flag(self, query: str, *args: object) -> bool:
        row = await self._db.fetchrow(query, *args)
        return bool(row and row["ok"])
