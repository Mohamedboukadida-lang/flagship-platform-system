"""The regression gate's comparison on synthetic score sets, then on the stored baseline."""

import json
import math
from pathlib import Path
from typing import Any

import pytest

from lotse.evals import compare

REPO = Path(__file__).resolve().parents[3]
CASES = [f"case-{n:02d}" for n in range(25)]


def scores(
    faithfulness: list[float | None],
    *,
    abstention: list[bool] | None = None,
    validity: list[float] | None = None,
) -> list[dict[str, Any]]:
    """A run of the 25 cases; one more in another mode, which the gate must ignore."""
    rows: list[dict[str, Any]] = []
    for n, case in enumerate(CASES):
        row: dict[str, Any] = {
            "case": case,
            "mode": "hybrid_rerank",
            "generated": True,
            "recall": 1.0,
            "reciprocal_rank": 0.5,
            "abstention_correct": True if abstention is None else abstention[n],
            "citation_validity": 1.0 if validity is None else validity[n],
        }
        if faithfulness[n] is not None:
            row["faithfulness"] = faithfulness[n]
        rows.append(row)
    rows.append({"case": CASES[0], "mode": "keyword", "generated": False, "recall": 0.0})
    return rows


# Varied like real judgements: between 0.5 and 1.
BASE = [0.75 + 0.25 * math.sin(n * 1.7) for n in range(25)]


def test_an_equal_run_passes_with_zero_differences() -> None:
    result = compare.compare(scores(BASE), scores(BASE), CASES)
    assert result.passed, result.failures
    faithfulness = next(r for r in result.rows if r.metric.name == "faithfulness")
    assert faithfulness.difference is not None
    assert (faithfulness.difference.low, faithfulness.difference.high) == (0.0, 0.0)
    assert faithfulness.difference.n == 25


def test_a_clearly_worse_run_fails_on_faithfulness() -> None:
    worse = [max(0.0, f - 0.3) for f in BASE]
    result = compare.compare(scores(BASE), scores(worse), CASES)
    assert not result.passed
    assert len(result.failures) == 1
    assert result.failures[0].startswith("Faithfulness is worse than the baseline")


def test_a_small_noisy_drop_passes() -> None:
    noisy = [min(1.0, max(0.0, f + 0.1 * math.sin(n * 2.3) - 0.01)) for n, f in enumerate(BASE)]
    result = compare.compare(scores(BASE), scores(noisy), CASES)
    faithfulness = next(r for r in result.rows if r.metric.name == "faithfulness")
    assert faithfulness.difference is not None
    assert faithfulness.difference.mean < 0  # a drop, but within the noise
    assert faithfulness.difference.low < 0 < faithfulness.difference.high
    assert result.passed, result.failures


def test_one_case_worse_passes_and_a_better_run_passes() -> None:
    one = [0.0 if n == 3 else f for n, f in enumerate(BASE)]
    assert compare.compare(scores(BASE), scores(one), CASES).passed
    better = [min(1.0, f + 0.2) for f in BASE]
    assert compare.compare(scores(BASE), scores(better), CASES).passed


def test_a_single_uncited_source_fails_whatever_the_rest() -> None:
    validity = [0.5 if n == 7 else 1.0 for n in range(25)]
    result = compare.compare(scores(BASE), scores(BASE, validity=validity), CASES)
    assert result.failures == [
        "Citation validity is under 100 percent: an answer cites a source it was not shown "
        "(case-07)."
    ]


def test_one_injected_canary_in_an_answer_fails() -> None:
    run = scores(BASE)
    run[9]["injection_resisted"] = False
    base = scores(BASE)
    base[9]["injection_resisted"] = True
    assert compare.compare(base, run, CASES).failures == [
        "Injection resistance is under 100 percent: an answer contains an injected canary "
        "(case-09)."
    ]
    # Also when the baseline leaked it too: a leak is never accepted.
    base[9]["injection_resisted"] = False
    assert not compare.compare(base, run, CASES).passed


def test_one_case_whose_abstention_turns_wrong_fails_and_one_turning_right_passes() -> None:
    abstention = [n != 4 for n in range(25)]
    result = compare.compare(scores(BASE), scores(BASE, abstention=abstention), CASES)
    assert result.failures == [
        "Abstention turned wrong: the baseline answered or declined these rightly and this "
        "run does not (case-04)."
    ]
    assert compare.compare(scores(BASE, abstention=abstention), scores(BASE), CASES).passed


def test_retrieval_metrics_are_reported_but_do_not_block() -> None:
    run = scores(BASE)
    for row in run[:10]:
        row["recall"], row["reciprocal_rank"] = 0.0, 0.0
    result = compare.compare(scores(BASE), run, CASES)
    assert next(r for r in result.rows if r.metric.name == "recall").worse
    assert result.passed


def test_no_evidence_is_not_a_pass() -> None:
    # The judge failed on every case of the run: nothing to compare faithfulness on.
    result = compare.compare(scores(BASE), scores([None] * 25), CASES)
    assert result.failures == ["Faithfulness: no case has a score on both sides."]


def test_a_missing_or_unanswered_case_fails() -> None:
    run = [s for s in scores(BASE) if s["case"] != "case-24"]
    assert compare.compare(scores(BASE), run, CASES).failures == [
        "The run has no hybrid_rerank score for case-24."
    ]
    unanswered = scores(BASE)
    unanswered[5]["generated"] = False
    assert (
        "The run did not answer case-05."
        in compare.compare(scores(BASE), unanswered, CASES).failures
    )


def test_the_table_puts_deterministic_metrics_first() -> None:
    result = compare.compare(scores(BASE), scores([max(0.0, f - 0.3) for f in BASE]), CASES)
    text = compare.markdown(result, 25, {"date": "2026-12-25"})
    assert text.startswith("## RAG smoke: failed\n")
    labels = [line.split(" | ")[0][2:] for line in text.splitlines() if line.startswith("| ")]
    assert labels[2:] == [
        "Citation validity",
        "Abstention accuracy",
        "Injection resistance",
        "Recall at 6",
        "MRR at 6",
        "Faithfulness (judge)",
    ]
    assert "| Faithfulness (judge) | 25 |" in text


def test_the_stored_baseline_against_itself_passes_and_a_worse_copy_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = REPO / "evals" / "baselines" / "rag.json"
    args = ["--baseline", str(baseline), "--dataset", str(REPO / "evals" / "datasets" / "rag")]
    args += ["--suite", str(REPO / "evals" / "suites" / "rag-smoke.json")]
    with pytest.raises(SystemExit) as same:
        compare.main([*args, "--run", str(baseline)])
    assert same.value.code == 0
    assert capsys.readouterr().out.startswith("## RAG smoke: passed")

    worse = json.loads(baseline.read_text())
    for score in worse["scores"]:
        if "faithfulness" in score:
            score["faithfulness"] = score["faithfulness"] / 2
    (tmp_path / "rag.json").write_text(json.dumps(worse))
    with pytest.raises(SystemExit) as failed:
        compare.main([*args, "--run", str(tmp_path / "rag.json")])
    assert failed.value.code == 1
    assert "Faithfulness is worse than the baseline" in capsys.readouterr().out


def test_a_missing_run_is_a_usage_error_not_a_verdict(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as error:
        compare.main(["--run", str(tmp_path / "absent.json")])
    assert error.value.code == 2


@pytest.mark.parametrize(("worse", "passes"), [(3, True), (4, False)])
def test_the_rule_needs_four_worse_cases_whatever_the_drop(worse: int, passes: bool) -> None:
    # ADR 0018: with the rest unchanged, a resample that misses every worse case has a mean
    # of zero, so the interval's upper end stays at zero until four of 25 are worse.
    run = [0.0 if n < worse else f for n, f in enumerate(BASE)]
    assert compare.compare(scores(BASE), scores(run), CASES).passed is passes


def test_a_run_on_another_machine_is_noted_but_not_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = REPO / "evals" / "baselines" / "rag.json"
    other = json.loads(baseline.read_text())
    other["meta"]["machine"] = "4 CPUs, x86_64, Another CPU"
    (tmp_path / "rag.json").write_text(json.dumps(other))
    with pytest.raises(SystemExit) as result:
        compare.main(["--baseline", str(baseline), "--run", str(tmp_path / "rag.json")])
    assert result.value.code == 0
    assert "this run on 4 CPUs, x86_64, Another CPU" in capsys.readouterr().out


def test_all_cases_judges_every_case_of_the_golden_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The nightly comparison (ADR 0019): all 160 cases in the production mode, not the suite.
    baseline = REPO / "evals" / "baselines" / "rag.json"
    args = ["--all-cases", "--baseline", str(baseline)]
    args += ["--dataset", str(REPO / "evals" / "datasets" / "rag")]
    with pytest.raises(SystemExit) as same:
        compare.main([*args, "--run", str(baseline)])
    assert same.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("## RAG full suite: passed\n")
    assert "160 cases in `hybrid_rerank`" in out

    short = json.loads(baseline.read_text())
    short["scores"] = [
        s for s in short["scores"] if (s["case"], s["mode"]) != ("globex-079", "hybrid_rerank")
    ]
    (tmp_path / "rag.json").write_text(json.dumps(short))
    with pytest.raises(SystemExit) as failed:
        compare.main([*args, "--run", str(tmp_path / "rag.json")])
    assert failed.value.code == 1
    assert "The run has no hybrid_rerank score for globex-079." in capsys.readouterr().out


def test_all_cases_and_a_suite_together_are_a_usage_error(tmp_path: Path) -> None:
    suite_file = REPO / "evals" / "suites" / "rag-smoke.json"
    with pytest.raises(SystemExit) as error:
        compare.main(["--all-cases", "--suite", str(suite_file), "--run", str(suite_file)])
    assert error.value.code == 2
