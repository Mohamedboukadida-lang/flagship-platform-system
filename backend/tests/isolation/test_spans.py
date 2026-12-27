"""Isolation of the trace store (migration 0010), as the runtime roles.

Each tenant stores one span through the trace writer, the path the app uses, so the setup
itself proves the app role can write its own tenant's spans.
"""

from datetime import UTC, datetime
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, traces
from lotse.core.ids import new_id
from lotse.core.traces import SpanRow

from ..conftest import PLATFORM_PASSWORD, TEST_DB, World, dsn

INSERT = (
    "INSERT INTO spans (tenant_id, trace_id, span_id, name, kind, started_at, duration_ms, "
    "status) VALUES (:t, :trace, '00000000000000ff', 'forged', 'internal', now(), 1, 'unset')"
)


def row(tenant: UUID, trace_id: str) -> SpanRow:
    return SpanRow(
        tenant_id=tenant,
        trace_id=trace_id,
        span_id="0" * 15 + "1",
        parent_span_id=None,
        name="work",
        kind="internal",
        started_at=datetime.now(UTC),
        duration_ms=1.0,
        status="unset",
        failure_code=None,
        attributes={},
        events=[],
    )


def buffer_of(*rows: SpanRow) -> traces.SpanBuffer:
    buffer = traces.SpanBuffer()
    buffer.put(*rows)
    return buffer


@pytest.fixture
async def stored(sessions: async_sessionmaker[AsyncSession], world: World) -> None:
    buffer = buffer_of(row(world.tenant_a, "a" * 32), row(world.tenant_b, "b" * 32))
    writer = traces.TraceWriter(sessions, buffer)
    await writer.flush()
    assert (writer.written, writer.failed) == (2, 0)


async def test_a_tenant_reads_only_its_own_spans(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        rows = (await session.execute(text("SELECT tenant_id, trace_id FROM spans"))).all()
        guessed = await session.execute(
            text("SELECT 1 FROM spans WHERE trace_id = :trace"), {"trace": "b" * 32}
        )
        assert guessed.all() == []
    assert [(r.tenant_id, r.trace_id) for r in rows] == [(world.tenant_a, "a" * 32)]


async def test_a_tenant_cannot_write_into_another_tenant(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(text(INSERT), {"t": world.tenant_b, "trace": "c" * 32})


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE spans SET name = 'changed'",
        "DELETE FROM spans",
        "SELECT prune_spans(now())",
    ],
)
async def test_the_app_role_cannot_change_or_prune_spans(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(text(statement))


async def test_the_platform_role_prunes_but_cannot_read_spans(
    admin: asyncpg.Connection, world: World, stored: None
) -> None:
    conn = await asyncpg.connect(dsn("lotse_platform", PLATFORM_PASSWORD, TEST_DB))
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("SELECT * FROM spans")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM spans")
        # Nothing is old enough: the function runs and deletes nothing.
        assert await conn.fetchval("SELECT prune_spans(now() - interval '7 days')") == 0
    finally:
        await conn.close()
    assert await admin.fetchval("SELECT count(*) FROM spans") == 2


async def test_spans_go_with_their_tenant(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, stored: None
) -> None:
    gone = new_id()
    await admin.execute("INSERT INTO tenants (id, name, slug) VALUES ($1, 'Gone', 'gone')", gone)
    await traces.TraceWriter(sessions, buffer_of(row(gone, "d" * 32))).flush()
    assert await admin.fetchval("SELECT count(*) FROM spans") == 3
    await admin.execute("DELETE FROM tenants WHERE id = $1", gone)
    assert await admin.fetchval("SELECT count(*) FROM spans WHERE tenant_id = $1", gone) == 0
    assert await admin.fetchval("SELECT count(*) FROM spans") == 2
