"""rag.service.retrieve as lotse_app: what it embeds per mode, and that it searches as asked."""

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.llm.embeddings import Embeddings
from lotse.llm.fake import FakeEmbeddingClient
from lotse.modules.documents.service import SearchHit
from lotse.modules.rag import service

from ..conftest import World
from .test_search import principal, seed, unit

PREFIX = "search_query: "


async def retrieve(
    sessions: async_sessionmaker[AsyncSession],
    world: World,
    embeddings: Embeddings,
    query: str,
    mode: str,
) -> list[SearchHit]:
    adam = principal(world, world.adam)
    async with db.tenant_session_for(sessions, adam.tenant_id, adam.user_id) as session:
        return await service.retrieve(session, adam, embeddings, query, mode=mode)


async def test_keyword_mode_embeds_nothing(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_a, world.alice, [("parental leave rule", unit(3))])
    client = FakeEmbeddingClient()
    embeddings = Embeddings(client, model="embed", query_prefix=PREFIX)
    hits = await retrieve(sessions, world, embeddings, "parental leave", "keyword")
    assert [h.content for h in hits] == ["parental leave rule"]
    assert client.calls == []


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
async def test_other_modes_embed_the_query_once_as_a_query(
    admin: asyncpg.Connection,
    sessions: async_sessionmaker[AsyncSession],
    world: World,
    mode: str,
) -> None:
    client = FakeEmbeddingClient()
    # The chunk's vector is the query's own, so only a correctly prefixed query ranks it first.
    target = client.vector(PREFIX + "zzz")
    await seed(
        admin,
        world.tenant_a,
        world.alice,
        [("canteen hours", unit(5)), ("the chunk", target), ("remote work", unit(6))],
    )
    embeddings = Embeddings(client, model="embed", query_prefix=PREFIX)
    hits = await retrieve(sessions, world, embeddings, "zzz", mode)
    assert client.calls == [("embed", 1)]
    assert hits[0].content == "the chunk"
    assert hits[0].dense_rank == 1
