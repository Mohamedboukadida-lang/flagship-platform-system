"""Isolation of data sources, SQL examples and the audit log (migration 0013), as the app role.

Each tenant writes one row of each table through its own tenant session, the path the
services will use, so the setup itself proves the app role can write its own rows.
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

EMBEDDING = "[" + ",".join(["0.1"] * 768) + "]"

INSERT_SOURCE = (
    "INSERT INTO data_sources (id, tenant_id, name, dsn_ciphertext, created_by) "
    "VALUES (:id, :tenant, :name, :dsn, :user)"
)
INSERT_EXAMPLE = (
    "INSERT INTO sql_examples (id, tenant_id, data_source_id, question, sql, embedding, "
    "created_by) VALUES (:id, :tenant, :source, :question, 'SELECT 1', "
    "CAST(:embedding AS vector), :user)"
)
INSERT_AUDIT = (
    "INSERT INTO audit_log (id, tenant_id, actor_id, action, target_type, target_id) "
    "VALUES (:id, :tenant, :user, 'datasource.create', 'data_source', :target)"
)
TABLES = ["data_sources", "sql_examples", "audit_log"]


class Rows:
    def __init__(self) -> None:
        self.source_a, self.source_b = new_id(), new_id()


async def write_tenant_rows(
    sessions: async_sessionmaker[AsyncSession], tenant: UUID, user: UUID, source: UUID
) -> None:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        await session.execute(
            text(INSERT_SOURCE),
            {"id": source, "tenant": tenant, "name": "Shop", "dsn": bytes(40), "user": user},
        )
        await session.execute(
            text(INSERT_EXAMPLE),
            {
                "id": new_id(),
                "tenant": tenant,
                "source": source,
                "question": "How many orders?",
                "embedding": EMBEDDING,
                "user": user,
            },
        )
        await session.execute(
            text(INSERT_AUDIT),
            {"id": new_id(), "tenant": tenant, "user": user, "target": str(source)},
        )


@pytest.fixture
async def rows(sessions: async_sessionmaker[AsyncSession], world: World) -> Rows:
    r = Rows()
    await write_tenant_rows(sessions, world.tenant_a, world.alice, r.source_a)
    await write_tenant_rows(sessions, world.tenant_b, world.bob, r.source_b)
    return r


@pytest.mark.parametrize("table", TABLES)
async def test_a_tenant_sees_only_its_own_rows(
    sessions: async_sessionmaker[AsyncSession], world: World, rows: Rows, table: str
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        seen = (await session.execute(text(f"SELECT tenant_id FROM {table}"))).all()
        guessed = await session.execute(
            text(f"SELECT 1 FROM {table} WHERE tenant_id = :tenant"), {"tenant": world.tenant_b}
        )
        assert guessed.all() == []
    assert [r.tenant_id for r in seen] == [world.tenant_a]


@pytest.mark.parametrize("table", TABLES)
async def test_a_tenant_cannot_write_a_row_for_another_tenant(
    sessions: async_sessionmaker[AsyncSession], world: World, rows: Rows, table: str
) -> None:
    statement, params = {
        "data_sources": (
            INSERT_SOURCE,
            {"name": "Other", "dsn": bytes(40), "user": None},
        ),
        "sql_examples": (
            INSERT_EXAMPLE,
            {"source": rows.source_b, "question": "Q", "embedding": EMBEDDING, "user": None},
        ),
        "audit_log": (INSERT_AUDIT, {"user": world.alice, "target": "x"}),
    }[table]
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(
                text(statement), {"id": new_id(), "tenant": world.tenant_b, **params}
            )


async def test_an_example_cannot_point_at_another_tenants_source(
    sessions: async_sessionmaker[AsyncSession], world: World, rows: Rows
) -> None:
    with pytest.raises(DBAPIError, match="sql_examples_tenant_id_data_source_id_fkey"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(
                text(INSERT_EXAMPLE),
                {
                    "id": new_id(),
                    "tenant": world.tenant_a,
                    "source": rows.source_b,
                    "question": "Guessed",
                    "embedding": EMBEDDING,
                    "user": world.alice,
                },
            )


async def test_another_tenants_source_cannot_be_changed_or_deleted(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    rows: Rows,
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        changed = await session.execute(
            text("UPDATE data_sources SET status = 'disabled' WHERE id = :id"),
            {"id": rows.source_b},
        )
        deleted = await session.execute(
            text("DELETE FROM data_sources WHERE id = :id"), {"id": rows.source_b}
        )
        assert (changed.rowcount, deleted.rowcount) == (0, 0)
    status = await admin.fetchval("SELECT status FROM data_sources WHERE id = $1", rows.source_b)
    assert status == "active"


@pytest.mark.parametrize(
    "statement", ["UPDATE audit_log SET action = 'x.y'", "DELETE FROM audit_log"]
)
async def test_the_app_role_cannot_rewrite_the_audit_log(
    sessions: async_sessionmaker[AsyncSession], world: World, rows: Rows, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(text(statement))


async def test_deleting_a_source_deletes_its_examples_and_keeps_the_audit(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    rows: Rows,
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        await session.execute(
            text("DELETE FROM data_sources WHERE id = :id"), {"id": rows.source_a}
        )
    counts = await admin.fetchrow(
        "SELECT (SELECT count(*) FROM sql_examples WHERE tenant_id = $1) AS examples, "
        "(SELECT count(*) FROM audit_log WHERE tenant_id = $1) AS audit",
        world.tenant_a,
    )
    assert (counts["examples"], counts["audit"]) == (0, 1)


async def test_a_member_who_leaves_leaves_their_source_behind(
    admin: asyncpg.Connection, world: World, rows: Rows
) -> None:
    await admin.execute(
        "DELETE FROM memberships WHERE tenant_id = $1 AND user_id = $2", world.tenant_a, world.alice
    )
    source = await admin.fetchrow(
        "SELECT created_by FROM data_sources WHERE id = $1", rows.source_a
    )
    example = await admin.fetchval(
        "SELECT created_by FROM sql_examples WHERE data_source_id = $1", rows.source_a
    )
    actor = await admin.fetchval(
        "SELECT actor_id FROM audit_log WHERE tenant_id = $1", world.tenant_a
    )
    assert source is not None
    assert source["created_by"] is None
    assert example is None
    assert actor == world.alice  # the record stays as it was


async def test_deleting_a_tenant_deletes_its_rows(
    admin: asyncpg.Connection, world: World, rows: Rows
) -> None:
    await admin.execute("DELETE FROM tenants WHERE id = $1", world.tenant_a)
    for table in TABLES:
        left = await admin.fetch(f"SELECT DISTINCT tenant_id FROM {table}")
        assert [r["tenant_id"] for r in left] == [world.tenant_b], table
