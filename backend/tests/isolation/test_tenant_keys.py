"""Isolation of wrapped data keys (migration 0012), as the runtime roles.

Each tenant stores one key as the app role, the path the keyring uses on first use, so the
setup itself proves the app role can write its own tenant's key.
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
    "INSERT INTO tenant_keys (id, tenant_id, version, provider, key_ref, wrapped) "
    "VALUES (:id, :tenant, :version, 'local', 'local:test', :wrapped)"
)


async def insert(
    sessions: async_sessionmaker[AsyncSession], tenant: UUID, user: UUID, version: int
) -> None:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        await session.execute(
            text(INSERT),
            {"id": new_id(), "tenant": tenant, "version": version, "wrapped": bytes(40)},
        )


@pytest.fixture
async def stored(sessions: async_sessionmaker[AsyncSession], world: World) -> None:
    await insert(sessions, world.tenant_a, world.alice, 1)
    await insert(sessions, world.tenant_b, world.bob, 1)


async def test_a_tenant_reads_only_its_own_keys(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
        rows = (await session.execute(text("SELECT tenant_id FROM tenant_keys"))).all()
        guessed = await session.execute(
            text("SELECT 1 FROM tenant_keys WHERE tenant_id = :tenant"),
            {"tenant": world.tenant_b},
        )
        assert guessed.all() == []
    assert [r.tenant_id for r in rows] == [world.tenant_a]


async def test_a_tenant_cannot_store_a_key_for_another_tenant(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(
                text(INSERT),
                {"id": new_id(), "tenant": world.tenant_b, "version": 2, "wrapped": bytes(40)},
            )


async def test_one_key_per_tenant_and_version(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None
) -> None:
    with pytest.raises(DBAPIError, match="tenant_keys_tenant_id_version_key"):
        await insert(sessions, world.tenant_a, world.alice, 1)


@pytest.mark.parametrize(
    "statement", ["UPDATE tenant_keys SET wrapped = '\\x00'", "DELETE FROM tenant_keys"]
)
async def test_the_app_role_cannot_replace_or_delete_a_key(
    sessions: async_sessionmaker[AsyncSession], world: World, stored: None, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await session.execute(text(statement))


async def test_deleting_a_tenant_deletes_its_keys(
    admin: asyncpg.Connection, world: World, stored: None
) -> None:
    await admin.execute("DELETE FROM tenants WHERE id = $1", world.tenant_b)
    assert await admin.fetchval("SELECT count(*) FROM tenant_keys") == 1
