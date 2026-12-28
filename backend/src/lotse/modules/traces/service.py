"""Traces (spec section 13, forensics viewer): a tenant's stored spans, read as traces.

A trace is listed by its root span (no parent), newest first. The failure detectors run
here, when a trace is read, so their verdicts also cover traces stored before a rule
existed or before the abstention threshold changed.
"""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core import errors, tracing
from lotse.core.auth import Principal
from lotse.core.ids import new_id
from lotse.core.traces import SpanRow
from lotse.modules.chat import service as chat
from lotse.modules.traces.detectors import Diagnosis, FailureCode, diagnose
from lotse.modules.traces.schemas import (
    CandidateOut,
    FailureOut,
    PromoteIn,
    SpanOut,
    TraceOut,
    TracePage,
    TraceSummary,
)

PERMISSION = "traces:read"
PROMOTE = "traces:promote"
MAX_SPANS = 2000  # per trace and response; an ingest of a large file can have more
BATCH = 100  # traces read at a time while filtering by failure code
SCAN = 500  # traces looked at per request while filtering by failure code


@dataclass(frozen=True, slots=True)
class Filters:
    purpose: str | None = None  # a model call's purpose, e.g. rag.answer
    failure: FailureCode | None = None
    since: datetime | None = None  # the root span started at or after
    until: datetime | None = None  # ... and before


@dataclass(frozen=True, slots=True)
class _Root:
    trace_id: str
    started_at: datetime


def _cursor(root: _Root) -> str:
    raw = json.dumps([root.started_at.isoformat(), root.trace_id])
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _read_cursor(cursor: str) -> _Root:
    try:
        at, trace_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is None or not isinstance(trace_id, str):
            raise ValueError("cursor without zone or trace id")
        if len(trace_id) != 32 or trace_id.strip("0123456789abcdef"):
            raise ValueError("cursor trace id")
        return _Root(trace_id, moment)
    except (ValueError, TypeError, binascii.Error):
        raise errors.BadRequest("malformed cursor", public_detail="Invalid cursor") from None


async def _roots(
    session: AsyncSession, filters: Filters, after: _Root | None, limit: int
) -> list[_Root]:
    rows = (
        await session.execute(
            text(
                "SELECT trace_id, started_at FROM spans r WHERE parent_span_id IS NULL "
                "AND (CAST(:since AS timestamptz) IS NULL OR started_at >= :since) "
                "AND (CAST(:until AS timestamptz) IS NULL OR started_at < :until) "
                "AND (CAST(:at AS timestamptz) IS NULL "
                "     OR (started_at, trace_id) < (CAST(:at AS timestamptz), :after)) "
                "AND (CAST(:purpose AS text) IS NULL OR EXISTS ("
                "     SELECT 1 FROM spans p WHERE p.tenant_id = r.tenant_id "
                "     AND p.trace_id = r.trace_id AND p.attributes ->> :key = :purpose)) "
                "ORDER BY started_at DESC, trace_id DESC LIMIT :limit"
            ),
            {
                "since": filters.since,
                "until": filters.until,
                "at": after.started_at if after else None,
                "after": after.trace_id if after else None,
                "purpose": filters.purpose,
                "key": tracing.PURPOSE,
                "limit": limit,
            },
        )
    ).all()
    return [_Root(r.trace_id, r.started_at) for r in rows]


async def _spans(session: AsyncSession, trace_ids: Sequence[str]) -> dict[str, list[SpanRow]]:
    """Each trace's spans by start time, at most MAX_SPANS + 1 of them (to tell truncation)."""
    rows = (
        await session.execute(
            text(
                "SELECT * FROM ("
                "  SELECT tenant_id, trace_id, span_id, parent_span_id, name, kind, started_at, "
                "         duration_ms, status, failure_code, attributes::text AS attributes, "
                "         events::text AS events, row_number() OVER ("
                "           PARTITION BY trace_id ORDER BY started_at, span_id) AS n "
                "  FROM spans WHERE trace_id = ANY(CAST(:ids AS text[]))"
                ") s WHERE n <= :most ORDER BY trace_id, n"
            ),
            {"ids": list(trace_ids), "most": MAX_SPANS + 1},
        )
    ).all()
    by_trace: dict[str, list[SpanRow]] = {t: [] for t in trace_ids}
    for r in rows:
        by_trace[r.trace_id].append(
            SpanRow(
                tenant_id=r.tenant_id,
                trace_id=r.trace_id,
                span_id=r.span_id,
                parent_span_id=r.parent_span_id,
                name=r.name,
                kind=r.kind,
                started_at=r.started_at,
                duration_ms=r.duration_ms,
                status=r.status,
                failure_code=r.failure_code,
                attributes=json.loads(r.attributes),
                events=json.loads(r.events),
            )
        )
    return by_trace


def _number(attributes: dict[str, Any], key: str) -> float | None:
    value = attributes.get(key)
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _int(attributes: dict[str, Any], key: str) -> int | None:
    value = _number(attributes, key)
    return int(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class _Read:
    spans: list[SpanRow]
    truncated: bool
    diagnosis: Diagnosis


def _summary(trace_id: str, read: _Read) -> TraceSummary:
    spans = read.spans
    start = min(s.started_at for s in spans)
    end = max(s.started_at.timestamp() * 1000 + s.duration_ms for s in spans)
    root = next((s for s in spans if s.parent_span_id is None), spans[0])
    statuses = {s.status for s in spans}
    failures = [FailureOut(code=f.code, span_id=f.span_id) for f in read.diagnosis.failures]
    purposes = {s.attributes.get(tracing.PURPOSE) for s in spans}
    return TraceSummary(
        trace_id=trace_id,
        name=root.name,
        started_at=start,
        duration_ms=max(end - start.timestamp() * 1000, 0.0),
        span_count=len(spans),
        status="error" if "error" in statuses else "ok" if "ok" in statuses else "unset",
        purposes=sorted(p for p in purposes if isinstance(p, str)),
        failures=failures,
        first_failure=failures[0] if failures else None,
        input_tokens=sum(_int(s.attributes, tracing.GEN_AI_INPUT_TOKENS) or 0 for s in spans),
        output_tokens=sum(_int(s.attributes, tracing.GEN_AI_OUTPUT_TOKENS) or 0 for s in spans),
        cost_usd=sum(_number(s.attributes, tracing.COST_USD) or 0.0 for s in spans),
    )


async def _read(
    session: AsyncSession, principal: Principal, trace_ids: Sequence[str], threshold: float | None
) -> dict[str, _Read]:
    """The traces' spans with their diagnosis; a trace with no spans is left out."""
    by_trace = await _spans(session, trace_ids)
    rated_down = await chat.traces_rated_down(session, principal, trace_ids)
    reads = {}
    for trace_id, rows in by_trace.items():
        if not rows:
            continue
        kept = rows[:MAX_SPANS]
        diagnosis = diagnose(kept, not_helpful=trace_id in rated_down, threshold=threshold)
        reads[trace_id] = _Read(kept, len(rows) > MAX_SPANS, diagnosis)
    return reads


async def list_traces(
    session: AsyncSession,
    principal: Principal,
    filters: Filters,
    *,
    limit: int,
    cursor: str | None,
    threshold: float | None,
) -> TracePage:
    """The tenant's traces, newest first. With a failure code, only traces with that failure;
    then a page looks at most SCAN traces and returns a cursor to go on from."""
    principal.require(PERMISSION)
    position = _read_cursor(cursor) if cursor is not None else None
    batch = BATCH if filters.failure is not None else limit + 1
    items: list[TraceSummary] = []
    last: _Root | None = None  # of the last item returned
    scanned = 0
    while scanned < SCAN:
        roots = await _roots(session, filters, position, batch)
        reads = await _read(session, principal, [r.trace_id for r in roots], threshold)
        for root in roots:
            scanned += 1
            position = root
            read = reads.get(root.trace_id)
            if read is None:
                continue
            summary = _summary(root.trace_id, read)
            if filters.failure is not None and filters.failure not in {
                f.code for f in summary.failures
            }:
                continue
            if len(items) == limit:
                return TracePage(items=items, next_cursor=_cursor(last) if last else None)
            items.append(summary)
            last = root
        if len(roots) < batch:
            return TracePage(items=items, next_cursor=None)
    return TracePage(items=items, next_cursor=_cursor(position) if position else None)


async def get_trace(
    session: AsyncSession, principal: Principal, trace_id: str, *, threshold: float | None
) -> TraceOut:
    """One trace with its spans, each with the failures marked on it. Another tenant's trace
    is not found: row-level security shows it no spans."""
    principal.require(PERMISSION)
    read = (await _read(session, principal, [trace_id], threshold)).get(trace_id)
    if read is None:
        raise errors.NotFound("trace not found")
    summary = _summary(trace_id, read)
    start = summary.started_at
    marks: dict[str, list[FailureCode]] = {}
    for failure in read.diagnosis.failures:
        marks.setdefault(failure.span_id, []).append(failure.code)
    spans = [
        SpanOut.model_validate(
            {
                "span_id": s.span_id,
                "parent_span_id": s.parent_span_id,
                "name": s.name,
                "kind": s.kind,
                "started_at": s.started_at,
                "offset_ms": (s.started_at - start).total_seconds() * 1000,
                "duration_ms": s.duration_ms,
                "status": s.status,
                "failure_code": s.failure_code,
                "failures": marks.get(s.span_id, []),
                "input_tokens": _int(s.attributes, tracing.GEN_AI_INPUT_TOKENS),
                "output_tokens": _int(s.attributes, tracing.GEN_AI_OUTPUT_TOKENS),
                "cost_usd": _number(s.attributes, tracing.COST_USD),
                "attributes": s.attributes,
                "events": s.events,
            }
        )
        for s in read.spans
    ]
    return TraceOut.model_validate(
        {**summary.model_dump(), "spans": spans, "truncated": read.truncated}
    )


async def promote(
    session: AsyncSession,
    principal: Principal,
    trace_id: str,
    body: PromoteIn,
    *,
    threshold: float | None,
) -> tuple[CandidateOut, bool]:
    """A failed chat turn's trace as a candidate test case, and whether it is new. Promoting
    a trace again returns its candidate unchanged."""
    principal.require(PROMOTE)
    read = (await _read(session, principal, [trace_id], threshold)).get(trace_id)
    if read is None:
        raise errors.NotFound("trace not found")
    found = [f.code for f in read.diagnosis.failures]
    if not found:
        raise errors.Conflict("trace has no failure", public_detail="The trace has no failure")
    if body.failure is not None and body.failure not in found:
        raise errors.Conflict(
            "failure not in trace", public_detail=f"The trace has no {body.failure} failure"
        )
    turn = next((s for s in read.spans if s.name == "chat.turn"), None)
    question = turn.attributes.get(tracing.MESSAGE_ID) if turn else None
    if not isinstance(question, str):
        raise errors.Conflict(
            "trace has no chat turn", public_detail="Only a chat turn can become a test case"
        )
    existing = await _candidate(session, trace_id)
    if existing is not None:
        return existing, False
    try:
        case = await chat.turn_case(session, principal, trace_id, UUID(question))
    except errors.NotFound:
        raise errors.Conflict(
            "question gone", public_detail="The question is no longer stored"
        ) from None
    passages = [
        {"document_id": str(p.document_id), "chunk_id": str(p.chunk_id), "text": p.text}
        for p in case.passages
    ]
    inserted = await session.execute(
        text(
            "INSERT INTO eval_candidates (id, tenant_id, trace_id, failure_code, question, "
            "passages, note, created_by) "
            "VALUES (:id, :tenant, :trace, :failure, :question, CAST(:passages AS jsonb), :note, "
            ":user) ON CONFLICT (tenant_id, trace_id) DO NOTHING RETURNING id"
        ),
        {
            "id": new_id(),
            "tenant": principal.tenant_id,
            "trace": trace_id,
            "failure": body.failure or found[0],
            "question": case.question,
            "passages": json.dumps(passages),
            "note": body.note,
            "user": principal.user_id,
        },
    )
    # Nothing returned: a concurrent promotion of the same trace stored it first.
    created = inserted.one_or_none() is not None
    stored = await _candidate(session, trace_id)
    if stored is None:
        raise errors.AppError("candidate not stored")
    return stored, created


async def _candidate(session: AsyncSession, trace_id: str) -> CandidateOut | None:
    row = (
        await session.execute(
            text(
                "SELECT id, trace_id, failure_code, question, passages::text AS passages, note, "
                "created_at FROM eval_candidates WHERE trace_id = :trace"
            ),
            {"trace": trace_id},
        )
    ).one_or_none()
    if row is None:
        return None
    return CandidateOut(
        id=row.id,
        trace_id=row.trace_id,
        failure=row.failure_code,
        question=row.question,
        passages=json.loads(row.passages),
        note=row.note,
        created_at=row.created_at,
    )
