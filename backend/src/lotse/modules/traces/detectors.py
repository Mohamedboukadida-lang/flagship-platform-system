"""Failure detectors (spec section 13, forensics viewer): rules over one trace's stored spans.

They run when a trace is read, not when it is written, so a new or changed rule applies to
old traces too. Each rule marks the span where the failure shows; `diagnose` lists them in
the order they happened and names the first. A span fails when it ends, so the first failure
is the one that ended first: a retrieval miss is found before the wrong answer it causes,
whose turn ends last.

Pure functions: no database, no clock, no settings. What is not in the spans (the user's
feedback, the abstention threshold in force now) is passed in.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from lotse.core import errors, tracing
from lotse.core.traces import SpanRow


class FailureCode(StrEnum):
    RETRIEVAL_MISS = "RETRIEVAL_MISS"  # nothing good enough was retrieved
    UNSUPPORTED_CLAIM = "UNSUPPORTED_CLAIM"  # the citation check dropped sentences
    SCHEMA_VIOLATION = "SCHEMA_VIOLATION"  # model output invalid, even after the repair
    PROVIDER_ERROR = "PROVIDER_ERROR"  # every model target failed
    WRONG_ANSWER = "WRONG_ANSWER"  # the user said the answer was not helpful
    # Defined now; their detectors come with the features (M5 to M7).
    TOOL_ARG_ERROR = "TOOL_ARG_ERROR"
    GUARDRAIL_BLOCK = "GUARDRAIL_BLOCK"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    LOOP = "LOOP"


@dataclass(frozen=True, slots=True)
class Failure:
    code: FailureCode
    span_id: str


@dataclass(frozen=True, slots=True)
class Diagnosis:
    failures: tuple[Failure, ...]  # in the order their spans ended

    @property
    def first(self) -> Failure | None:
        return self.failures[0] if self.failures else None


# The answer step's abstentions that mean retrieval found nothing worth answering from
# (`AbstainReason` in modules/rag/service.py). "not_in_sources" is the model's own verdict.
RETRIEVAL_ABSTENTIONS = frozenset({"no_candidates", "low_score"})


def _descendants(spans: Sequence[SpanRow], root: SpanRow) -> list[SpanRow]:
    found, frontier = [], {root.span_id}
    while frontier:
        level = [s for s in spans if s.parent_span_id in frontier]
        found += level
        frontier = {s.span_id for s in level}
    return found


def retrieval_miss(spans: Sequence[SpanRow], threshold: float | None = None) -> Iterable[Failure]:
    """The answer step abstained because retrieval found nothing good enough, or the top
    rerank score is under `threshold` (the one in force now, which may be newer than the
    trace). Marked on the rerank span, where the score is; without one, on the answer span."""
    for answer in (s for s in spans if s.name == "rag.answer"):
        siblings = [s for s in spans if s.parent_span_id == answer.parent_span_id]
        rerank = next((s for s in siblings if s.name == "rag.rerank"), None)
        top = rerank.attributes.get(tracing.RAG_TOP_SCORE) if rerank else None
        low = threshold is not None and isinstance(top, int | float) and top < threshold
        if answer.attributes.get(tracing.RAG_ABSTAINED) in RETRIEVAL_ABSTENTIONS or low:
            yield Failure(FailureCode.RETRIEVAL_MISS, (rerank or answer).span_id)


def unsupported_claim(spans: Sequence[SpanRow]) -> Iterable[Failure]:
    """The citation check dropped at least one sentence of the model's answer."""
    for check in (s for s in spans if s.name == "rag.citations"):
        dropped = check.attributes.get(tracing.RAG_DROPPED)
        if isinstance(dropped, int) and dropped > 0:
            yield Failure(FailureCode.UNSUPPORTED_CLAIM, check.span_id)


def _origins(spans: Sequence[SpanRow], code: str) -> list[SpanRow]:
    """The spans with failure code `code` where it started. An error can pass up through
    spans that record only its type (the gateway's own exception, under `rag.answer`) to one
    that records the code again (`chat.turn`), so the origin is a span with that code and
    no descendant with it."""
    failed = [s for s in spans if s.failure_code == code]
    return [s for s in failed if not any(d.failure_code == code for d in _descendants(spans, s))]


def schema_violation(spans: Sequence[SpanRow]) -> Iterable[Failure]:
    """Model output failed validation, after the one repair the answer step allows."""
    for span in _origins(spans, errors.ValidationFailed.code):
        yield Failure(FailureCode.SCHEMA_VIOLATION, span.span_id)


def provider_error(spans: Sequence[SpanRow]) -> Iterable[Failure]:
    """A model call failed on every target. The gateway's span carries the code only after
    its fallbacks and retries are spent."""
    for span in _origins(spans, errors.ProviderError.code):
        yield Failure(FailureCode.PROVIDER_ERROR, span.span_id)


def wrong_answer(spans: Sequence[SpanRow], not_helpful: bool) -> Iterable[Failure]:
    """The answer of this trace got a "Not helpful". Marked on the turn that produced it."""
    if not not_helpful:
        return
    for turn in (s for s in spans if s.name == "chat.turn"):
        yield Failure(FailureCode.WRONG_ANSWER, turn.span_id)


def diagnose(
    spans: Sequence[SpanRow], *, not_helpful: bool = False, threshold: float | None = None
) -> Diagnosis:
    """Every failure in one trace, in the order their spans ended, each span and code once."""
    found = {
        *retrieval_miss(spans, threshold),
        *unsupported_claim(spans),
        *schema_violation(spans),
        *provider_error(spans),
        *wrong_answer(spans, not_helpful),
    }
    by_id = {s.span_id: s for s in spans}
    codes = list(FailureCode)

    def order(failure: Failure) -> tuple[float, float, int]:
        span = by_id[failure.span_id]
        ended = span.started_at.timestamp() * 1000 + span.duration_ms
        # Same end: the span that started later is the inner one, where it happened.
        return (ended, -span.started_at.timestamp(), codes.index(failure.code))

    return Diagnosis(tuple(sorted(found, key=order)))
