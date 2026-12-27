"""The trace store (spec section 13, ADR 0017): finished spans in the tenant table `spans`.

- `SPAN_BUFFER` is a span processor, one per process. A span that starts under a parent
  with a tenant gets the same tenant; a span with no tenant is not stored. A finished span
  becomes a row with an allowlist of attributes only, and waits in a bounded buffer.
- `TraceWriter` drains the buffer every few seconds and writes each tenant's rows in a
  transaction of that tenant, apart from any request: a failed write loses those spans
  (counted and logged, by count only) and never fails or slows a request.
- `python -m lotse.core.traces prune` deletes spans older than the retention period. The
  chart runs it daily.

Spans are diagnostics: when the buffer is full the oldest are dropped, and nothing is
retried. PostgreSQL stays the source of truth for everything else.
"""

import argparse
import asyncio
import contextlib
import json
import logging
import logging.config
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from opentelemetry import context, trace
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core.db import PlatformDB, tenant_session_for
from lotse.core.tracing import FAILURE_CODE, TENANT_ID
from lotse.settings import RetentionSettings

log = logging.getLogger("lotse.core.traces")  # also under `python -m`

BUFFER_SPANS = 10_000  # about 10 MB at most; beyond it the oldest spans are dropped
BATCH_SPANS = 500  # rows per write
FLUSH_SECONDS = 2.0

# What a stored span may say about itself. Ours are ids, counts, names and codes. Of the
# HTTP instrumentation's, the route template, method and status only: its URL has the
# query string, and the user agent and client address are personal data.
_KEEP_PREFIXES = ("app.", "gen_ai.")
_KEEP_KEYS = frozenset(
    {
        "http.method",
        "http.route",
        "http.status_code",
        "http.request.method",
        "http.response.status_code",
        "error.type",
    }
)
_TEXT_CHARS = 200
_EVENTS = 20
_NAME_CHARS = 200


@dataclass(frozen=True, slots=True)
class SpanRow:
    tenant_id: UUID
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    kind: str
    started_at: datetime
    duration_ms: float
    status: str
    failure_code: str | None
    attributes: dict[str, Any]
    events: list[dict[str, Any]]


def _kept(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    for key, value in (attributes or {}).items():
        if key == TENANT_ID or not (key in _KEEP_KEYS or key.startswith(_KEEP_PREFIXES)):
            continue
        if isinstance(value, str):
            value = value[:_TEXT_CHARS]
        elif not isinstance(value, bool | int | float):
            continue  # sequences: none of ours, and nothing a viewer needs
        kept[key] = value
    return kept


def _tenant(attributes: Mapping[str, Any] | None) -> UUID | None:
    value = (attributes or {}).get(TENANT_ID)
    try:
        return UUID(str(value)) if value is not None else None
    except ValueError:
        return None


def to_row(span: ReadableSpan) -> SpanRow | None:
    """The span as a row, or None when it belongs to no tenant or is incomplete."""
    tenant = _tenant(span.attributes)
    span_context = span.context
    if tenant is None or span_context is None or span.start_time is None or span.end_time is None:
        return None
    started = span.start_time
    failure = (span.attributes or {}).get(FAILURE_CODE)
    return SpanRow(
        tenant_id=tenant,
        trace_id=format(span_context.trace_id, "032x"),
        span_id=format(span_context.span_id, "016x"),
        parent_span_id=format(span.parent.span_id, "016x") if span.parent else None,
        name=span.name[:_NAME_CHARS],
        kind=span.kind.name.lower(),
        started_at=datetime.fromtimestamp(started / 1e9, UTC),
        duration_ms=max(span.end_time - started, 0) / 1e6,
        status=span.status.status_code.name.lower(),
        failure_code=failure if isinstance(failure, str) else None,
        attributes=_kept(span.attributes),
        events=[
            {
                "name": event.name[:_NAME_CHARS],
                "offset_ms": max(event.timestamp - started, 0) / 1e6,
                "attributes": _kept(event.attributes),
            }
            for event in span.events[:_EVENTS]
        ],
    )


class SpanBuffer(SpanProcessor):
    """Finished spans of tenants, as rows, waiting for the writer. Safe across threads."""

    def __init__(self, capacity: int = BUFFER_SPANS) -> None:
        self._rows: deque[SpanRow] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._installed: set[int] = set()
        self.dropped = 0  # oldest spans pushed out by a full buffer
        self.broken = 0  # spans that could not be turned into rows

    def install(self, provider: trace.TracerProvider) -> None:
        """Receive the spans of `provider`, once. One provider per process (core/tracing)."""
        if id(provider) in self._installed or not hasattr(provider, "add_span_processor"):
            return
        provider.add_span_processor(self)
        self._installed.add(id(provider))

    # The SDK calls these with no guard, inside the code that starts or ends the span: an
    # error here would fail that request or job. Count it and lose the span instead.

    def on_start(self, span: Span, parent_context: context.Context | None = None) -> None:
        """A span without a tenant of its own takes its local parent's."""
        try:
            if TENANT_ID in (span.attributes or {}):
                return
            parent = trace.get_current_span(parent_context)
            tenant = getattr(parent, "attributes", None) or {}
            if TENANT_ID in tenant:
                span.set_attribute(TENANT_ID, tenant[TENANT_ID])
        except Exception as exc:
            self._broken(exc)

    def on_end(self, span: ReadableSpan) -> None:
        try:
            row = to_row(span)
        except Exception as exc:
            self._broken(exc)
            return
        if row is not None:
            self.put(row)

    def _broken(self, exc: Exception) -> None:
        with self._lock:
            self.broken += 1
        log.warning("span not buffered", extra={"error": type(exc).__name__})

    def put(self, *rows: SpanRow) -> None:
        with self._lock:
            for row in rows:
                if len(self._rows) == self._rows.maxlen:
                    self.dropped += 1
                self._rows.append(row)

    def take(self, limit: int) -> list[SpanRow]:
        with self._lock:
            return [self._rows.popleft() for _ in range(min(limit, len(self._rows)))]

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()

    def __len__(self) -> int:
        return len(self._rows)

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True  # the writer flushes, on its own loop


SPAN_BUFFER = SpanBuffer()

_INSERT = text(
    """
    INSERT INTO spans (tenant_id, trace_id, span_id, parent_span_id, name, kind, started_at,
                       duration_ms, status, failure_code, attributes, events)
    VALUES (:tenant_id, :trace_id, :span_id, :parent_span_id, :name, :kind, :started_at,
            :duration_ms, :status, :failure_code, CAST(:attributes AS jsonb),
            CAST(:events AS jsonb))
    ON CONFLICT DO NOTHING
    """
)


class TraceWriter:
    """Writes buffered spans to `spans`, one transaction per tenant and batch."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        buffer: SpanBuffer = SPAN_BUFFER,
        *,
        interval: float = FLUSH_SECONDS,
        batch: int = BATCH_SPANS,
    ) -> None:
        self._sessions, self._buffer = sessions, buffer
        self._interval, self._batch = interval, batch
        self.written = 0
        self.failed = 0  # spans lost to failed writes

    async def run(self, stop: asyncio.Event) -> None:
        """Flush every `interval` until `stop` is set, then once more."""
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._interval)
            await self.flush()
        await self.flush()  # stop may have been set before the first pass

    async def flush(self) -> None:
        """Write everything buffered now. Never raises: a failure is counted and logged."""
        while rows := self._buffer.take(self._batch):
            by_tenant: dict[UUID, list[SpanRow]] = {}
            for row in rows:
                by_tenant.setdefault(row.tenant_id, []).append(row)
            for tenant_id, tenant_rows in by_tenant.items():
                await self._write(tenant_id, tenant_rows)

    async def _write(self, tenant_id: UUID, rows: Sequence[SpanRow]) -> None:
        try:
            async with tenant_session_for(self._sessions, tenant_id, None) as session:
                await session.execute(_INSERT, [_params(row) for row in rows])
        except Exception as exc:
            self.failed += len(rows)
            log.warning(
                "spans not stored",
                extra={
                    "tenant_id": str(tenant_id),
                    "spans": len(rows),
                    "error": type(exc).__name__,
                    "failed_total": self.failed,
                },
            )
            return
        self.written += len(rows)


def _params(row: SpanRow) -> dict[str, Any]:
    return {
        "tenant_id": row.tenant_id,
        "trace_id": row.trace_id,
        "span_id": row.span_id,
        "parent_span_id": row.parent_span_id,
        "name": row.name,
        "kind": row.kind,
        "started_at": row.started_at,
        "duration_ms": row.duration_ms,
        "status": row.status,
        "failure_code": row.failure_code,
        "attributes": json.dumps(row.attributes),
        "events": json.dumps(row.events),
    }


async def prune(platform: PlatformDB, days: int, now: datetime | None = None) -> int:
    """Deletes spans that started more than `days` ago, in every tenant. Returns how many."""
    before = (now or datetime.now(UTC)) - timedelta(days=days)
    row = await platform.fetchrow("SELECT prune_spans($1) AS deleted", before)
    return int(row["deleted"]) if row else 0


async def _prune(settings: RetentionSettings) -> None:
    platform = await PlatformDB.connect(settings.platform_database_url)
    try:
        deleted = await prune(platform, settings.trace_retention_days)
    finally:
        await platform.close()
    log.info("spans pruned", extra={"deleted": deleted, "days": settings.trace_retention_days})


def main() -> None:
    """`python -m lotse.core.traces prune`: the chart's daily retention job."""
    parser = argparse.ArgumentParser(prog="python -m lotse.core.traces")
    parser.add_argument("command", choices=["prune"])
    parser.add_argument("--log-config", type=Path, help="logging dictConfig as JSON")
    args = parser.parse_args()
    if args.log_config:
        logging.config.dictConfig(json.loads(args.log_config.read_text()))
    asyncio.run(_prune(RetentionSettings()))


if __name__ == "__main__":
    main()
