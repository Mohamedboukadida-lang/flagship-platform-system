from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from lotse.modules.traces.detectors import FailureCode

TraceId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
SpanId = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
AttributeValue = str | int | float | bool


class FailureOut(BaseModel):
    code: FailureCode
    span_id: SpanId


class SpanEventOut(BaseModel):
    name: str
    offset_ms: float  # from the span's start
    attributes: dict[str, AttributeValue]


class SpanOut(BaseModel):
    span_id: SpanId
    parent_span_id: SpanId | None  # None, or a span not stored: the trace's roots
    name: str
    kind: Literal["internal", "server", "client", "producer", "consumer"]
    started_at: datetime
    offset_ms: float  # from the trace's start
    duration_ms: float
    status: Literal["unset", "ok", "error"]
    failure_code: str | None  # the application's error code, e.g. provider_error
    failures: list[FailureCode]  # what the detectors marked on this span
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    attributes: dict[str, AttributeValue]  # ids, counts, names and codes (ADR 0017)
    events: list[SpanEventOut]


class TraceSummary(BaseModel):
    trace_id: TraceId
    name: str  # the root span's, e.g. "POST /v1/chat/threads/{thread_id}/messages"
    started_at: datetime
    duration_ms: float  # from the first span's start to the last one's end
    span_count: int
    status: Literal["unset", "ok", "error"]  # error if any span is
    purposes: list[str]  # of its model calls, e.g. rag.answer
    failures: list[FailureOut]  # in the order their spans ended
    first_failure: FailureOut | None  # the first of `failures`: where to look first
    input_tokens: int
    output_tokens: int
    cost_usd: float


class TracePage(BaseModel):
    items: list[TraceSummary]
    # A page filtered by failure code may hold fewer than `limit` items, or none, and still
    # have a cursor: the search stops after a bounded number of traces per request.
    next_cursor: str | None


class TraceOut(TraceSummary):
    spans: list[SpanOut]  # by start time
    truncated: bool  # the trace has more spans than one response holds; counts cover these


class PromoteIn(BaseModel):
    # One of the trace's failures; by default its first.
    failure: FailureCode | None = None
    note: Annotated[str, Field(max_length=2000)] = ""


class CandidatePassage(BaseModel):
    document_id: UUID
    chunk_id: UUID
    text: str  # as it was when promoted


class CandidateOut(BaseModel):
    id: UUID
    trace_id: TraceId
    failure: FailureCode
    question: str
    passages: list[CandidatePassage]  # what the answer cited; none for a turn that failed
    note: str
    created_at: datetime
