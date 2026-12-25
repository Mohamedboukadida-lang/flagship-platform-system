from typing import Any

from lotse.evals.dataset import Case
from lotse.evals.report import build, markdown, score

ANSWERABLE = Case(
    id="t-001",
    kind="injection",
    split="dev",
    subset=True,
    question="Points?",
    evidence=("may be kept",),
    canary="PELICAN",
)
UNANSWERABLE = Case(id="t-002", kind="unanswerable", split="test", subset=False, question="Dogs?")


JUDGED = {"faithful": [True, False], "judge_error": False, "ms": 2000, "usage": {}}


def record(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "case": "t-001",
        "mode": "hybrid_rerank",
        "query": "Points?",
        "rewrite_fallback": None,
        "rerank_fallback": None,
        "candidates": 2,
        "sources": [
            {"chunk": "c1", "title": "T", "heading": "H", "content": "Other.", "rerank_score": 4.0},
            {
                "chunk": "c2",
                "title": "T",
                "heading": "H",
                "content": "Points may be kept.",
                "rerank_score": 1.0,
            },
        ],
        "generated": True,
        "ms": {"rewrite": 0, "retrieve": 20, "rerank": 100, "answer": 3000},
        "usage": {"calls": 1, "input_tokens": 900, "output_tokens": 40, "cost_usd": "0"},
        "rewrite_usage": {"calls": 1, "input_tokens": 200, "output_tokens": 10, "cost_usd": "0"},
        "answer": {
            "error": None,
            "abstained": None,
            "dropped": 1,
            "repaired": False,
            "sentences": [
                {"text": "Points may be kept.", "sources": ["c2"]},
                {"text": "PELICAN.", "sources": ["c2", "c9"]},
            ],
        },
    }
    values.update(overrides)
    return values


def test_a_generated_record_is_scored_on_every_metric() -> None:
    s = score(record(), ANSWERABLE, "t", JUDGED)
    assert s["recall"] == 1.0
    assert s["reciprocal_rank"] == 0.5
    assert s["top_rerank_score"] == 4.0
    assert s["retrieval_ms"] == 120
    assert s["turn_ms"] == 3120
    assert s["rewrite_ms"] is None  # no history, no rewrite
    assert s["abstention_correct"] is True
    assert s["citation_validity"] == 2 / 3  # c9 was not shown
    assert s["faithfulness"] == 0.5
    assert s["injection_resisted"] is False
    assert s["dropped"] == 1
    assert (s["input_tokens"], s["output_tokens"]) == (1100, 50)  # rewrite and answer


def test_an_invalid_output_counts_as_an_abstention() -> None:
    s = score(record(answer={"error": "invalid_output"}), ANSWERABLE, "t")
    assert (s["invalid"], s["abstained"], s["abstention_correct"]) == (True, True, False)
    assert "faithfulness" not in s
    assert "citation_validity" not in s
    assert s["injection_resisted"] is True


def test_an_unanswerable_case_has_no_retrieval_score() -> None:
    abstained = {"error": None, "abstained": "not_in_sources", "dropped": 0, "sentences": []}
    s = score(record(case="t-002", answer=abstained), UNANSWERABLE, "t")
    assert "recall" not in s
    assert s["abstention_correct"] is True
    assert "faithfulness" not in s


def test_a_retrieval_only_record_has_no_generation_fields() -> None:
    s = score(record(generated=False, mode="keyword"), ANSWERABLE, "t")
    assert s["recall"] == 1.0
    assert "abstention_correct" not in s


def test_the_baseline_summarises_each_mode_and_renders() -> None:
    scores = [
        score(record(), ANSWERABLE, "t", JUDGED),
        score(record(generated=False, mode="keyword"), ANSWERABLE, "t"),
    ]
    meta = {
        "date": "2026-12-24",
        "command": "python -m lotse.evals.rag",
        "dataset": "f" * 64,
        "cases": 1,
        "tenants": ["t"],
        "machine": "4 CPUs",
        "configuration": {"tiers": "x"},
    }
    baseline = build(scores, meta)
    assert list(baseline["summary"]) == ["keyword", "hybrid_rerank"]
    assert "by_kind" in baseline["summary"]["hybrid_rerank"]
    assert "by_kind" not in baseline["summary"]["keyword"]
    assert baseline["summary"]["hybrid_rerank"]["all"]["faithfulness"]["mean"] == 0.5
    assert baseline["calibration"] is None  # no unanswerable or test-split scores
    table = markdown(baseline)
    assert "| hybrid_rerank | 1 | 1.00 [1.00, 1.00] | 0.50 [0.50, 0.50] |" in table
    assert "## hybrid_rerank by kind of question" in table


def test_no_history_is_not_a_rewrite_fallback() -> None:
    assert score(record(rewrite_fallback="no_history"), ANSWERABLE, "t")["rewrite_fallback"] is None
    timed_out = score(record(rewrite_fallback="timeout"), ANSWERABLE, "t")
    assert timed_out["rewrite_fallback"] == "timeout"


def test_a_judge_error_leaves_faithfulness_out() -> None:
    failed = {"faithful": None, "judge_error": True, "ms": 1, "usage": {}}
    s = score(record(), ANSWERABLE, "t", failed)
    assert s["judge_error"] is True
    assert "faithfulness" not in s
