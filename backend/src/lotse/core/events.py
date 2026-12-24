"""Event streams in Redis, for answers that stream to the browser (spec section 7, streaming).

The work that produces events writes them to a Redis stream; an HTTP response only reads the
stream. A client that loses its connection reads again from the last event it saw, so the
work never depends on the connection that started it. Redis is disposable: a lost stream
loses the live view of the work, never its result, which is in PostgreSQL.
"""

import json
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

from lotse.core.errors import StreamLost, problem_of

# A stream id as Redis writes it: milliseconds, a dash, a sequence number. Anything else in
# Last-Event-ID is ignored rather than passed to Redis.
_STREAM_ID = re.compile(r"\d{1,20}-\d{1,20}")
START = "0-0"
TERMINAL = frozenset({"done", "error"})
# Sent when the work stopped sending events: interrupted by a restart, or its stream expired.
_LOST = "The answer stopped before it finished. Send the message again."


def stream_id(value: str | None) -> str:
    """The id to read after: a client's Last-Event-ID if it is a stream id, else the start."""
    return value if value is not None and _STREAM_ID.fullmatch(value) else START


@dataclass(frozen=True, slots=True)
class Event:
    id: str | None  # None for an event that was never stored, such as a lost stream's error
    event: str
    data: Any

    def sse(self) -> bytes:
        lines = [] if self.id is None else [f"id: {self.id}"]
        lines += [f"event: {self.event}", f"data: {json.dumps(self.data)}"]
        return ("\n".join(lines) + "\n\n").encode()


KEEP_ALIVE = b": keep-alive\n\n"


def lost_event() -> Event:
    """The final event for a stream that is gone or went quiet. Not stored, so it has no id."""
    return Event(None, "error", problem_of(StreamLost(public_detail=_LOST)))


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _entries(reply: Any) -> list[Event]:
    """XREAD's reply for one stream, `[[key, [(id, {field: value}), ...]]]`, or `[]` when the
    block ran out (RESP2, bytes: the client's defaults)."""
    return [
        Event(_text(raw_id), _text(fields[b"event"]), json.loads(fields[b"data"]))
        for _, stream in reply
        for raw_id, fields in stream
    ]


class EventStreams:
    """Writes and reads streams. `block_ms` stays below the client's socket timeout, so a
    blocking read never looks like a dead connection."""

    def __init__(
        self,
        redis: Redis,
        *,
        ttl_seconds: int,
        max_events: int = 1000,
        block_ms: int = 1000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._max_events = max_events
        self._block_ms = block_ms
        self._clock = clock

    async def publish(self, key: str, event: str, data: Any) -> str:
        """Appends an event and renews the stream's lifetime; returns the event id."""
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.xadd(
                key,
                {"event": event, "data": json.dumps(data)},
                maxlen=self._max_events,
                approximate=False,  # a turn writes tens of events: exact trimming is cheap
            )
            pipe.expire(key, self._ttl)
            event_id, _ = await pipe.execute()
        return _text(event_id)

    async def exists(self, key: str) -> bool:
        return bool(await self._redis.exists(key))

    async def read(
        self, key: str, after: str = START, *, idle_seconds: float, keep_alive_seconds: float
    ) -> AsyncIterator[Event | None]:
        """Events after `after`, in order, until `done` or `error`.

        Yields None after `keep_alive_seconds` without an event, so the caller can keep the
        connection open. After `idle_seconds` without an event the work is presumed lost (its
        process ended) and a final `error` event, not stored, ends the read.
        """
        last_event = last_yield = self._clock()
        while True:
            entries = _entries(
                await self._redis.xread({key: after}, count=100, block=self._block_ms)
            )
            now = self._clock()
            for event in entries:
                after = event.id or after
                yield event
                if event.event in TERMINAL:
                    return
                last_event = last_yield = now
            if entries:
                continue
            if now - last_event >= idle_seconds:
                yield lost_event()
                return
            if now - last_yield >= keep_alive_seconds:
                last_yield = now
                yield None
