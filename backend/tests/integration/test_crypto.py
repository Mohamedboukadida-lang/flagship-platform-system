"""The keyring on `tenant_keys` through tenant sessions (core/crypto.py, migration 0012)."""

import asyncio
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.crypto import DecryptionFailed, Keyring, LocalKeyProvider, SqlKeyStore, StoredKey

from ..conftest import World

SECRET = b"postgresql://reader:pass@db.example.test/shop"


@pytest.fixture
def keyring() -> Keyring:
    return Keyring(LocalKeyProvider(bytes(range(32))))


async def encrypt(
    sessions: async_sessionmaker[AsyncSession], keyring: Keyring, tenant: UUID, user: UUID
) -> bytes:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        return await keyring.encrypt(SqlKeyStore(session), tenant, "data_source_dsn", SECRET)


async def decrypt(
    sessions: async_sessionmaker[AsyncSession],
    keyring: Keyring,
    tenant: UUID,
    user: UUID,
    blob: bytes,
) -> bytes:
    async with db.tenant_session_for(sessions, tenant, user) as session:
        return await keyring.decrypt(SqlKeyStore(session), tenant, "data_source_dsn", blob)


async def test_the_first_use_stores_one_wrapped_key_and_later_uses_reuse_it(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    keyring: Keyring,
) -> None:
    first = await encrypt(sessions, keyring, world.tenant_a, world.alice)
    second = await encrypt(sessions, keyring, world.tenant_a, world.alice)
    rows = await admin.fetch("SELECT tenant_id, version, provider, wrapped FROM tenant_keys")
    assert [(r["tenant_id"], r["version"], r["provider"]) for r in rows] == [
        (world.tenant_a, 1, "local")
    ]
    assert len(rows[0]["wrapped"]) == 12 + 32 + 16  # nonce, key, tag: never the key alone
    fresh = Keyring(LocalKeyProvider(bytes(range(32))))  # another process, empty cache
    for blob in (first, second):
        assert await decrypt(sessions, fresh, world.tenant_a, world.alice, blob) == SECRET


class MeetBeforeStoring(SqlKeyStore):
    """Both first uses have found no key before either stores one."""

    def __init__(self, session: AsyncSession, barrier: asyncio.Barrier) -> None:
        super().__init__(session)
        self._barrier = barrier

    async def add(self, tenant_id: UUID, stored: StoredKey) -> bool:
        await self._barrier.wait()
        return await super().add(tenant_id, stored)


async def test_two_first_uses_at_once_end_with_one_key(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
) -> None:
    barrier = asyncio.Barrier(2)

    async def first_use() -> bytes:
        keyring = Keyring(LocalKeyProvider(bytes(range(32))))
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            store = MeetBeforeStoring(session, barrier)
            return await keyring.encrypt(store, world.tenant_a, "data_source_dsn", SECRET)

    blobs = await asyncio.wait_for(asyncio.gather(first_use(), first_use()), timeout=30)
    assert await admin.fetchval("SELECT count(*) FROM tenant_keys") == 1
    reader = Keyring(LocalKeyProvider(bytes(range(32))))
    for blob in blobs:
        assert await decrypt(sessions, reader, world.tenant_a, world.alice, blob) == SECRET


async def test_a_session_cannot_make_or_use_another_tenants_key(
    sessions: async_sessionmaker[AsyncSession], world: World, keyring: Keyring
) -> None:
    blob = await encrypt(sessions, keyring, world.tenant_b, world.bob)
    # Tenant A's session asked for tenant B's key: it sees none, and may not store one.
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await keyring.encrypt(SqlKeyStore(session), world.tenant_b, "data_source_dsn", SECRET)
    with pytest.raises(DecryptionFailed, match="no data key"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await keyring.decrypt(SqlKeyStore(session), world.tenant_b, "data_source_dsn", blob)
