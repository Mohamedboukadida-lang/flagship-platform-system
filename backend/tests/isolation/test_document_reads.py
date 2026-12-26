"""The console's document reads (documents.service.list_documents and get_passage) as
lotse_app: another tenant, a restricted collection, a deleted document, an old version."""

from uuid import UUID

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.auth import Principal
from lotse.core.errors import NotFound
from lotse.modules.documents import service
from lotse.modules.documents.schemas import DocumentPage, PassageOut

from ..conftest import World
from .test_search import principal, seed, unit


async def documents(
    sessions: async_sessionmaker[AsyncSession], who: Principal, collection: UUID
) -> DocumentPage:
    async with db.tenant_session_for(sessions, who.tenant_id, who.user_id) as session:
        return await service.list_documents(session, who, collection, limit=50, cursor=None)


async def passage(
    sessions: async_sessionmaker[AsyncSession], who: Principal, document: UUID, chunk: UUID
) -> PassageOut:
    async with db.tenant_session_for(sessions, who.tenant_id, who.user_id) as session:
        return await service.get_passage(session, who, document, chunk)


async def first_chunk(admin: asyncpg.Connection, document: UUID) -> UUID:
    chunk: UUID = await admin.fetchval(
        "SELECT id FROM chunks WHERE document_id = $1 ORDER BY ordinal LIMIT 1", document
    )
    return chunk


async def test_another_tenants_admin_sees_neither_documents_nor_passages(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    collection, document = await seed(admin, world.tenant_a, world.alice, [("leave", unit(0))])
    chunk = await first_chunk(admin, document)
    # An admin passes collection_access for every collection: only row-level security is left.
    bob = principal(world, world.bob, "admin", tenant=world.tenant_b)
    with pytest.raises(NotFound):
        await documents(sessions, bob, collection)
    with pytest.raises(NotFound):
        await passage(sessions, bob, document, chunk)


async def test_a_restricted_collection_needs_a_grant_or_the_manage_permission(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    collection, document = await seed(
        admin, world.tenant_a, world.alice, [("minutes", unit(0))], visibility="restricted"
    )
    chunk = await first_chunk(admin, document)
    adam = principal(world, world.adam)
    with pytest.raises(NotFound):
        await documents(sessions, adam, collection)
    with pytest.raises(NotFound):
        await passage(sessions, adam, document, chunk)

    alice = principal(world, world.alice, "admin")
    assert [d.id for d in (await documents(sessions, alice, collection)).items] == [document]
    assert (await passage(sessions, alice, document, chunk)).content == "minutes"

    await admin.execute(
        "INSERT INTO collection_grants (tenant_id, collection_id, user_id, can_write) "
        "VALUES ($1, $2, $3, false)",
        world.tenant_a,
        collection,
        world.adam,
    )
    assert [d.id for d in (await documents(sessions, adam, collection)).items] == [document]
    assert (await passage(sessions, adam, document, chunk)).content == "minutes"


async def test_a_passage_is_found_only_under_its_own_document(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    _, document = await seed(admin, world.tenant_a, world.alice, [("leave", unit(0))])
    _, other = await seed(admin, world.tenant_a, world.alice, [("pay", unit(1))])
    adam = principal(world, world.adam)
    with pytest.raises(NotFound):
        await passage(sessions, adam, other, await first_chunk(admin, document))


async def test_a_deleted_document_is_neither_listed_nor_quoted(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    collection, document = await seed(
        admin, world.tenant_a, world.alice, [("leave", unit(0))], status="deleted"
    )
    adam = principal(world, world.adam)
    assert (await documents(sessions, adam, collection)).items == []
    with pytest.raises(NotFound):
        await passage(sessions, adam, document, await first_chunk(admin, document))


async def test_a_passage_says_whether_its_version_is_still_current(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    _, document = await seed(admin, world.tenant_a, world.alice, [("leave", unit(0))])
    chunk = await first_chunk(admin, document)
    adam = principal(world, world.adam)
    found = await passage(sessions, adam, document, chunk)
    assert (found.version, found.current) == (1, True)

    # A newer version became current while this chunk survived (re-ingest drops it later).
    await admin.execute("UPDATE documents SET current_version = 2 WHERE id = $1", document)
    found = await passage(sessions, adam, document, chunk)
    assert (found.version, found.current) == (1, False)
