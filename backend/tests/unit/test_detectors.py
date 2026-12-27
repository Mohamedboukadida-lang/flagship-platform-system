"""Failure detectors on span fixtures shaped like a stored chat turn."""

from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest

from lotse.core import tracing
from lotse.core.ids import new_id
from lotse.core.traces import SpanRow
from lotse.modules.rag.service import AbstainReason
from lotse.modules.traces.detectors import (
    RETRIEVAL_ABSTENTIONS,
    Failure,
    FailureCode,
    diagnose,
)

T0 = datetime(2026, 12, 27, 12, tzinfo=UTC)
TENANT = new_id()

# name: (parent, start ms, duration ms). The tree of a turn, as slice 2 stores it.
TURN = {
    "POST /v1/chat/threads/{thread_id}/messages": (None, 0, 30),
    "chat.turn": ("POST /v1/chat/threads/{thread_id}/messages", 20, 900),
    "rag.rewrite": ("chat.turn", 25, 50),
    "rag.retrieve": ("chat.turn", 80, 40),
    "llm.embed": ("rag.retrieve", 82, 20),
    "rag.rerank": ("chat.turn", 125, 100),
    "rag.answer": ("chat.turn", 230, 680),
    "llm.complete": ("rag.answer", 232, 650),
    "rag.citations": ("rag.answer", 890, 5),
}
HEALTHY: dict[str, dict[str, Any]] = {
    "rag.rerank": {tracing.RAG_TOP_SCORE: 4.2, tracing.RAG_SOURCES: 6},
    "rag.answer": {tracing.RAG_KEPT: 3, tracing.RAG_DROPPED: 0},
    "rag.citations": {tracing.RAG_SENTENCES: 3, tracing.RAG_KEPT: 3, tracing.RAG_DROPPED: 0},
}


def turn(
    attributes: dict[str, dict[str, Any]] | None = None,
    failures: dict[str, str] | None = None,
    without: tuple[str, ...] = (),
) -> list[SpanRow]:
    """A stored turn; `attributes` adds to the healthy ones, `failures` sets failure codes."""
    ids = {name: f"{i + 1:016x}" for i, name in enumerate(TURN)}
    rows = []
    for name, (parent, start, duration) in TURN.items():
        if name in without:
            continue
        code = (failures or {}).get(name)
        rows.append(
            SpanRow(
                tenant_id=TENANT,
                trace_id="a" * 32,
                span_id=ids[name],
                parent_span_id=ids[parent] if parent else None,
                name=name,
                kind="server" if parent is None else "internal",
                started_at=T0 + timedelta(milliseconds=start),
                duration_ms=duration,
                status="error" if code else "unset",
                failure_code=code,
                attributes={**HEALTHY.get(name, {}), **(attributes or {}).get(name, {})},
                events=[],
            )
        )
    return rows


def marked(rows: list[SpanRow], **kwargs: Any) -> list[tuple[FailureCode, str]]:
    names = {r.span_id: r.name for r in rows}
    return [(f.code, names[f.span_id]) for f in diagnose(rows, **kwargs).failures]


def test_a_healthy_turn_has_no_failure() -> None:
    diagnosis = diagnose(turn(), threshold=1.0)
    assert diagnosis.failures == ()
    assert diagnosis.first is None


@pytest.mark.parametrize("reason", ["no_candidates", "low_score"])
def test_an_abstention_for_want_of_sources_is_a_retrieval_miss_on_the_rerank(
    reason: str,
) -> None:
    rows = turn({"rag.answer": {tracing.RAG_ABSTAINED: reason}})
    assert marked(rows) == [(FailureCode.RETRIEVAL_MISS, "rag.rerank")]


def test_a_top_score_under_todays_threshold_is_a_retrieval_miss_in_an_old_trace() -> None:
    rows = turn({"rag.rerank": {tracing.RAG_TOP_SCORE: -2.5}})  # answered at the time
    assert marked(rows, threshold=0.0) == [(FailureCode.RETRIEVAL_MISS, "rag.rerank")]
    assert marked(rows, threshold=-3.0) == []
    assert marked(rows) == []  # no threshold: the score alone says nothing


def test_the_models_own_abstention_is_no_retrieval_miss() -> None:
    rows = turn({"rag.answer": {tracing.RAG_ABSTAINED: "not_in_sources"}})
    assert marked(rows, threshold=1.0) == []


def test_without_a_rerank_span_the_miss_is_marked_on_the_answer() -> None:
    rows = turn({"rag.answer": {tracing.RAG_ABSTAINED: "no_candidates"}}, without=("rag.rerank",))
    assert marked(rows) == [(FailureCode.RETRIEVAL_MISS, "rag.answer")]


def test_dropped_sentences_are_an_unsupported_claim_on_the_citation_check() -> None:
    rows = turn({"rag.citations": {tracing.RAG_DROPPED: 2}})
    assert marked(rows) == [(FailureCode.UNSUPPORTED_CLAIM, "rag.citations")]


def test_invalid_output_is_a_schema_violation_where_it_started() -> None:
    codes = {"rag.answer": "model_output_invalid", "chat.turn": "model_output_invalid"}
    rows = turn(failures=codes, without=("rag.citations",))
    assert marked(rows) == [(FailureCode.SCHEMA_VIOLATION, "rag.answer")]


def test_a_failed_model_call_is_a_provider_error_on_the_call() -> None:
    codes = {"llm.complete": "provider_error", "chat.turn": "provider_error"}
    rows = turn(failures=codes, without=("rag.citations",))
    assert marked(rows) == [(FailureCode.PROVIDER_ERROR, "llm.complete")]


def test_other_failure_codes_are_not_diagnosed() -> None:
    rows = turn(failures={"chat.turn": "turn_timeout"})
    assert marked(rows) == []


def test_not_helpful_is_a_wrong_answer_on_the_turn() -> None:
    assert marked(turn(), not_helpful=True) == [(FailureCode.WRONG_ANSWER, "chat.turn")]
    assert marked(turn(), not_helpful=False) == []


def test_the_first_failure_is_the_one_that_ended_first() -> None:
    rows = turn(
        {"rag.answer": {tracing.RAG_ABSTAINED: "low_score"}},
        without=("llm.complete", "rag.citations"),
    )
    diagnosis = diagnose(rows, not_helpful=True)
    names = {r.span_id: r.name for r in rows}
    assert [(f.code, names[f.span_id]) for f in diagnosis.failures] == [
        (FailureCode.RETRIEVAL_MISS, "rag.rerank"),
        (FailureCode.WRONG_ANSWER, "chat.turn"),  # started first, ended last
    ]
    assert diagnosis.first == diagnosis.failures[0]


def test_two_failures_inside_the_answer_come_in_order() -> None:
    rows = turn(
        {"rag.citations": {tracing.RAG_DROPPED: 1}}, failures={"llm.complete": "provider_error"}
    )
    assert marked(rows) == [
        (FailureCode.PROVIDER_ERROR, "llm.complete"),  # ended at 882 ms
        (FailureCode.UNSUPPORTED_CLAIM, "rag.citations"),  # ended at 895 ms
    ]


def test_a_span_with_two_failures_lists_both() -> None:
    rows = turn(
        {"rag.answer": {tracing.RAG_ABSTAINED: "no_candidates"}},
        failures={"rag.answer": "provider_error"},
        without=("rag.rerank", "llm.complete", "rag.citations"),
    )
    assert {f.code for f in diagnose(rows).failures} == {
        FailureCode.RETRIEVAL_MISS,
        FailureCode.PROVIDER_ERROR,
    }
    assert len(diagnose(rows).failures) == 2


def test_the_taxonomy_is_the_specs() -> None:
    assert [c.value for c in FailureCode] == [
        "RETRIEVAL_MISS",
        "UNSUPPORTED_CLAIM",
        "SCHEMA_VIOLATION",
        "PROVIDER_ERROR",
        "WRONG_ANSWER",
        "TOOL_ARG_ERROR",
        "GUARDRAIL_BLOCK",
        "BUDGET_EXCEEDED",
        "LOOP",
    ]


def test_the_retrieval_abstentions_are_reasons_the_answer_step_gives() -> None:
    assert set(get_args(AbstainReason)) - RETRIEVAL_ABSTENTIONS == {"not_in_sources"}


def test_a_failure_names_its_span() -> None:
    assert Failure(FailureCode.LOOP, "0" * 16).span_id == "0" * 16
