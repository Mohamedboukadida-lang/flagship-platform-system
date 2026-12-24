"""Event streams and idempotency keys against the test Redis (database 15)."""

import json
from collections.abc import AsyncIterator, Iterator
from uuid import UUID

import pytest
from redis.asyncio import Redis

from lotse.core.errors import Conflict
from lotse.core.events import Event, EventStreams, stream_id
from lotse.core.idempotency import Idempotency, request_hash
from lotse.core.ids import new_id

from ..conftest import REDIS_URL


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    yield client
    await client.flushdb()
    await client.aclose()


def ticks(step: float) -> Iterator[float]:
    """A clock that moves `step` seconds each time it is read."""
    now = 0.0
    while True:
        yield now
        now += step


async def collect(
    streams: EventStreams, key: str, after: str = "0-0", idle: float = 60, keep_alive: float = 15
) -> list[Event | None]:
    return [
        e async for e in streams.read(key, after, idle_seconds=idle, keep_alive_seconds=keep_alive)
    ]


async def test_events_are_read_in_order_until_the_stream_ends(redis: Redis) -> None:
    streams = EventStreams(redis, ttl_seconds=60)
    key = f"test:{new_id()}"
    first = await streams.publish(key, "status", {"stage": "retrieving"})
    second = await streams.publish(key, "token", {"text": "Two days."})
    done = await streams.publish(key, "done", {"message_id": "m"})
    await streams.publish(key, "token", {"text": "after the end"})
    assert await collect(streams, key) == [
        Event(first, "status", {"stage": "retrieving"}),
        Event(second, "token", {"text": "Two days."}),
        Event(done, "done", {"message_id": "m"}),
    ]


async def test_a_reader_resumes_after_the_last_event_it_saw(redis: Redis) -> None:
    streams = EventStreams(redis, ttl_seconds=60)
    key = f"test:{new_id()}"
    first = await streams.publish(key, "status", {"stage": "retrieving"})
    second = await streams.publish(key, "error", {"code": "provider_error"})
    assert await collect(streams, key, after=first) == [
        Event(second, "error", {"code": "provider_error"})
    ]


async def test_each_event_renews_the_streams_lifetime_and_old_events_are_trimmed(
    redis: Redis,
) -> None:
    streams = EventStreams(redis, ttl_seconds=60, max_events=2)
    key = f"test:{new_id()}"
    await streams.publish(key, "token", {"text": "a"})
    await redis.expire(key, 5)
    await streams.publish(key, "token", {"text": "b"})
    await streams.publish(key, "token", {"text": "c"})
    assert 55 < await redis.ttl(key) <= 60
    assert [e.data["text"] for e in await redis_events(redis, key)] == ["b", "c"]


async def redis_events(redis: Redis, key: str) -> list[Event]:
    return [
        Event(i.decode(), f[b"event"].decode(), json.loads(f[b"data"]))
        for i, f in await redis.xrange(key)
    ]


async def test_silence_brings_keep_alives_and_then_a_lost_stream_error(redis: Redis) -> None:
    clock = ticks(1.0)
    streams = EventStreams(redis, ttl_seconds=60, block_ms=1, clock=lambda: next(clock))
    events = await collect(streams, f"test:{new_id()}", idle=5, keep_alive=2)
    # Read at 0; empty reads at 1, 2 (keep-alive), 3, 4 (keep-alive), 5 (idle: lost).
    assert events[:2] == [None, None]
    assert len(events) == 3
    lost = events[2]
    assert lost is not None
    assert (lost.id, lost.event, lost.data["code"], lost.data["status"]) == (
        None,
        "error",
        "stream_lost",
        503,
    )


async def test_an_event_resets_the_silence(redis: Redis) -> None:
    clock = ticks(1.0)
    streams = EventStreams(redis, ttl_seconds=60, block_ms=1, clock=lambda: next(clock))
    key = f"test:{new_id()}"
    await streams.publish(key, "status", {"stage": "generating"})
    events = await collect(streams, key, idle=3, keep_alive=1)
    # The event arrives at 1, so silence counts from there: keep-alives at 2 and 3, and the
    # stream is lost at 4, three seconds after the event rather than after the start.
    assert [None if e is None else e.event for e in events] == ["status", None, None, "error"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "0-0"),
        ("1798148881254-0", "1798148881254-0"),
        ("1798148881254-12", "1798148881254-12"),
        ("$", "0-0"),
        ("+", "0-0"),
        ("1-2-3", "0-0"),
        ("1798148881254-0\n", "0-0"),
        ("", "0-0"),
    ],
)
def test_only_a_stream_id_is_used_as_last_event_id(header: str | None, expected: str) -> None:
    assert stream_id(header) == expected


def test_an_event_is_written_as_server_sent_event_lines() -> None:
    assert Event("1-0", "token", {"text": "a\nb"}).sse() == (
        b'id: 1-0\nevent: token\ndata: {"text": "a\\nb"}\n\n'
    )
    assert Event(None, "error", {}).sse() == b"event: error\ndata: {}\n\n"


# Idempotency keys.

TENANT, USER = new_id(), new_id()


async def test_a_replay_returns_the_first_result_and_another_body_conflicts(
    redis: Redis,
) -> None:
    keys = Idempotency(redis, ttl_seconds=60)
    first, second = new_id(), new_id()
    assert await keys.claim(TENANT, USER, "chat.thread", "key-00001", "body", first) == first
    assert await keys.claim(TENANT, USER, "chat.thread", "key-00001", "body", second) == first
    with pytest.raises(Conflict):
        await keys.claim(TENANT, USER, "chat.thread", "key-00001", "other", second)
    [name] = await redis.keys("idem:*")
    assert b"key-00001" not in name  # the client's key is hashed
    assert 0 < await redis.ttl(name) <= 60


@pytest.mark.parametrize(
    "other", [(new_id(), USER, "s"), (TENANT, new_id(), "s"), (TENANT, USER, "t")]
)
async def test_a_key_belongs_to_one_tenant_user_and_scope(
    redis: Redis, other: tuple[UUID, UUID, str]
) -> None:
    keys = Idempotency(redis)
    first, second = new_id(), new_id()
    await keys.claim(TENANT, USER, "s", "key-00001", "body", first)
    assert await keys.claim(*other, "key-00001", "body", second) == second


async def test_releasing_a_failed_claim_lets_a_retry_do_the_work(redis: Redis) -> None:
    keys = Idempotency(redis)
    failed, retry, later = new_id(), new_id(), new_id()
    await keys.claim(TENANT, USER, "s", "key-00001", "body", failed)
    await keys.release(TENANT, USER, "s", "key-00001", failed)
    assert await keys.claim(TENANT, USER, "s", "key-00001", "body", retry) == retry
    # A stale release, from the failed attempt, leaves the retry's claim alone.
    await keys.release(TENANT, USER, "s", "key-00001", failed)
    assert await keys.claim(TENANT, USER, "s", "key-00001", "body", later) == retry


def test_the_request_hash_ignores_key_order_but_not_values() -> None:
    assert request_hash({"a": 1, "b": "x"}) == request_hash({"b": "x", "a": 1})
    assert request_hash({"a": 1}) != request_hash({"a": 2})
