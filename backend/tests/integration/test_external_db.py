"""Pools to tenant databases (core/external_db.py, M5 slice 3): bounded, pinned, closed.

Against the test Postgres as the superuser: what is tested here is the pool, not a role.
"""

import asyncio
import ipaddress
from collections.abc import AsyncIterator

import pytest

from lotse.core import external_db
from lotse.core.external_db import AddressRefused, ConnectFailed, Key, Pools, Target
from lotse.core.ids import new_id

from ..conftest import ADMIN_PASSWORD, PG_HOST

HOST, PORT = PG_HOST.split(":")
ALLOW = [ipaddress.ip_network("127.0.0.1/32")]


class Loader:
    """Counts how often a pool's target is loaded (in the app: decrypted)."""

    def __init__(self, host: str = HOST, password: str = ADMIN_PASSWORD) -> None:
        self.calls = 0
        self.host, self.password = host, password

    async def __call__(self) -> Target:
        self.calls += 1
        return Target(self.host, int(PORT), "postgres", "postgres", self.password, "disable")


def key() -> Key:
    return (new_id(), new_id())


@pytest.fixture
async def pools() -> AsyncIterator[Pools]:
    made = Pools(allowed=ALLOW, timeout=5, size=2, max_pools=2)
    yield made
    await made.close()


async def test_a_pool_is_made_once_per_source_and_pinned_to_the_checked_address(
    pools: Pools, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookups: list[str] = []

    async def lookup(host: str, port: int) -> list[str]:
        lookups.append(host)
        return ["127.0.0.1"]

    monkeypatch.setattr(external_db, "_getaddrinfo", lookup)
    load, k = Loader(host="db.example.test"), key()
    pool = await pools.get(k, load)
    assert await pools.get(k, load) is pool
    assert load.calls == 1
    assert pool.address == ipaddress.ip_address("127.0.0.1")
    assert pool.size() == 0  # no connection until one is acquired
    for _ in range(3):
        async with pool.acquire() as conn:
            assert await conn.fetchrow("SELECT 1 AS one") == {"one": 1}
    # New connections go to the pinned address: the name was looked up once.
    assert lookups == ["db.example.test"]


async def test_a_pool_never_opens_more_than_its_size(pools: Pools) -> None:
    pool = await pools.get(key(), Loader())
    most = 0

    async def hold() -> None:
        nonlocal most
        async with pool.acquire() as conn:
            most = max(most, pool.size())
            await conn.execute("SELECT pg_sleep(0.2)")

    await asyncio.gather(*(hold() for _ in range(5)))
    assert most == 2
    assert pool.size() <= 2


async def test_the_least_recently_used_pool_is_closed_past_the_limit(pools: Pools) -> None:
    first, second, third = key(), key(), key()
    a = await pools.get(first, Loader())
    b = await pools.get(second, Loader())
    await pools.get(first, Loader())  # first is now the most recently used
    c = await pools.get(third, Loader())
    assert len(pools) == 2
    assert b.is_closed()
    assert not a.is_closed()
    assert not c.is_closed()


async def test_discard_and_close_close_the_pools(pools: Pools) -> None:
    first, second = key(), key()
    a = await pools.get(first, Loader())
    b = await pools.get(second, Loader())
    await pools.discard(first)
    assert a.is_closed()
    assert not b.is_closed()
    await pools.discard(first)  # nothing left to close: no error
    await pools.close()
    assert b.is_closed()
    assert len(pools) == 0


async def test_a_refused_address_makes_no_pool(pools: Pools) -> None:
    with pytest.raises(AddressRefused):
        await pools.get(key(), Loader(host="169.254.169.254"))
    assert len(pools) == 0


async def test_a_failed_login_surfaces_on_acquire_without_the_drivers_text(pools: Pools) -> None:
    pool = await pools.get(key(), Loader(password="wrong_pool_test_pw"))
    with pytest.raises(ConnectFailed) as failed:
        async with pool.acquire():
            pass
    assert failed.value.reason == "login_failed"
    assert str(failed.value) == "login_failed (sqlstate=28P01)"
