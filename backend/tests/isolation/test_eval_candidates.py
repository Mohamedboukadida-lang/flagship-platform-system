"""Isolation of candidate test cases (migration 0011), as the runtime roles.

Each tenant stores one candidate as the app role, the path the promote endpoint uses, so the
setup itself proves the app role can write its own tenant's candidates.
"""

from uuid import UUID

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.ids import new_id

from ..conftest import World

INSERT = (
    "INSERT INTO eval_candidates (id, tenant_id, trace_id, failure_code, question, created_by) "
    "VALUES (:id, :tenant, :trace, 'RETRIEVAL_MISS', 'A question?', :user)"
)


async def insert(
    sessions: async_sessionmaker[AsyncSession], tenant: UUID, user: UUID, trace: str
) -> None:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        await session.execute(
            text(INSERT), {"id": new_id(), "tenant": tenant, "trace": trace, "user": user}
        )


@pytest.fixture
async def stored(sessions: async_sessionmaker[AsyncSession], world: World) -> None:
    await insert(sessions, world.tenant_a, world.alice, "a" * 32)
    await insert(sessions, world.tenant_b, world.bob, "b" * 32)


async def test_a_tenant_reads_only_its_own_candidates(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        rows = (
            await session.execute(text("SELECT tenant_id, trace_id FROM eval_candidates"))
        ).all()
        guessed = await session.execute(
            text("SELECT 1 FROM eval_candidates WHERE trace_id = :trace"), {"trace": "b" * 32}
        )
        assert guessed.all() == []
    assert [(r.tenant_id, r.trace_id) for r in rows] == [(world.tenant_a, "a" * 32)]


async def test_a_tenant_cannot_write_into_another_tenant(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(
                text(INSERT),
                {"id": new_id(), "tenant": world.tenant_b, "trace": "c" * 32, "user": world.alice},
            )


async def test_another_tenant_may_promote_the_same_trace_id(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    """One candidate per trace and tenant: a trace id guessed from another tenant neither
    collides with nor reveals that tenant's candidate."""
    await insert(sessions, world.tenant_b, world.bob, "a" * 32)
    with pytest.raises(DBAPIError, match="eval_candidates_tenant_id_trace_id_key"):
        await insert(sessions, world.tenant_a, world.alice, "a" * 32)


@pytest.mark.parametrize(
    "statement", ["UPDATE eval_candidates SET note = 'changed'", "DELETE FROM eval_candidates"]
)
async def test_the_app_role_cannot_change_or_delete_candidates(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(text(statement))


async def test_a_candidate_outlives_its_author_but_not_its_tenant(
    admin: asyncpg.Connection, world: World, stored: None
) -> None:
    await admin.execute(
        "DELETE FROM memberships WHERE tenant_id = $1 AND user_id = $2", world.tenant_a, world.alice
    )
    authors = await admin.fetch("SELECT tenant_id, created_by FROM eval_candidates ORDER BY 1")
    assert {(r["tenant_id"], r["created_by"]) for r in authors} == {
        (world.tenant_a, None),
        (world.tenant_b, world.bob),
    }
    await admin.execute("DELETE FROM tenants WHERE id = $1", world.tenant_b)
    assert await admin.fetchval("SELECT count(*) FROM eval_candidates") == 1
