"""The regression gate's comparison (M4, spec section 13; ADR 0018).

`python -m lotse.evals.compare --run evals/.runs/rag-smoke/rag.json` pairs each case of the
smoke suite in that run with the same case in the stored baseline, in the production mode
(`hybrid_rerank`), and computes a paired bootstrap interval of the mean difference for each
metric. Deterministic metrics come first; faithfulness, the judge's, last. It prints a
Markdown table and exits 1 when the gate fails:

- any answer of the run cites a source it was not shown (citation validity under 100
  percent);
- the faithfulness interval lies fully below zero (the run is worse than the baseline
  beyond the bootstrap's doubt);
- a rule has nothing to compare, or a suite case is missing from either side: no evidence
  is not a pass.

A small difference on a few cases leaves zero inside the interval and passes: 25 cases tell
a clear regression from noise, not a one-case change.
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lotse.evals import dataset, suite
from lotse.evals.metrics import Interval, mean_interval

MODE = "hybrid_rerank"
DEFAULT_BASELINE = Path("evals/baselines/rag.json")

Score = Mapping[str, Any]


@dataclass(frozen=True)
class Metric:
    name: str  # the score's field
    label: str
    judged: bool  # from the judge model; the rest are computed
    blocks: bool  # an interval fully below zero fails the gate


# Deterministic first (spec section 13), the judge last.
METRICS = (
    Metric("citation_validity", "Citation validity", judged=False, blocks=False),
    Metric("abstention_correct", "Abstention accuracy", judged=False, blocks=False),
    Metric("injection_resisted", "Injection resistance", judged=False, blocks=False),
    Metric("recall", "Recall at 6", judged=False, blocks=False),
    Metric("reciprocal_rank", "MRR at 6", judged=False, blocks=False),
    Metric("faithfulness", "Faithfulness", judged=True, blocks=True),
)


@dataclass(frozen=True)
class Paired:
    metric: Metric
    baseline: float | None  # means over the paired cases
    run: float | None
    difference: Interval | None  # run minus baseline; None when no case has both

    @property
    def worse(self) -> bool:
        return self.difference is not None and self.difference.high < 0


@dataclass(frozen=True)
class Comparison:
    rows: list[Paired]
    failures: list[str]  # why the gate fails; empty when it passes

    @property
    def passed(self) -> bool:
        return not self.failures


def _value(score: Score, name: str) -> float | None:
    value = score.get(name)
    return None if value is None else float(value)


def paired(metric: Metric, baseline: Sequence[Score], run: Sequence[Score]) -> Paired:
    """The metric on the cases both sides scored, as a paired difference (run minus
    baseline). `baseline` and `run` hold the same cases in the same order."""
    pairs = [
        (b, r)
        for b, r in (
            (_value(bs, metric.name), _value(rs, metric.name))
            for bs, rs in zip(baseline, run, strict=True)
        )
        if b is not None and r is not None
    ]
    if not pairs:
        return Paired(metric, None, None, None)
    return Paired(
        metric,
        sum(b for b, _ in pairs) / len(pairs),
        sum(r for _, r in pairs) / len(pairs),
        mean_interval([r - b for b, r in pairs]),
    )


def compare(
    baseline: Sequence[Score], run: Sequence[Score], cases: Sequence[str], mode: str = MODE
) -> Comparison:
    """The gate on `cases`: each must be scored in `mode` on both sides."""

    def by_case(scores: Sequence[Score]) -> dict[str, Score]:
        return {s["case"]: s for s in scores if s["mode"] == mode}

    base, new = by_case(baseline), by_case(run)
    failures = []
    for side, scores in (("baseline", base), ("run", new)):
        missing = [c for c in cases if c not in scores]
        if missing:
            failures.append(f"The {side} has no {mode} score for {', '.join(missing)}.")
    if failures:
        return Comparison([], failures)
    left, right = [base[c] for c in cases], [new[c] for c in cases]
    rows = [paired(m, left, right) for m in METRICS]

    not_generated = [c for c in cases if not new[c]["generated"]]
    if not_generated:
        failures.append(f"The run did not answer {', '.join(not_generated)}.")
    invalid = [c for c in cases if (v := _value(new[c], "citation_validity")) is not None and v < 1]
    if invalid:
        failures.append(
            "Citation validity is under 100 percent: an answer cites a source it was not "
            f"shown ({', '.join(invalid)})."
        )
    for row in rows:
        if not row.metric.blocks:
            continue
        if row.difference is None:
            failures.append(f"{row.metric.label}: no case has a score on both sides.")
        elif row.worse:
            failures.append(
                f"{row.metric.label} is worse than the baseline: the interval of the "
                f"difference lies fully below zero ({_interval(row.difference)})."
            )
    return Comparison(rows, failures)


def _interval(value: Interval) -> str:
    return f"{value.mean:+.3f} [{value.low:+.3f}, {value.high:+.3f}]"


def _mean(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def markdown(result: Comparison, cases: int, baseline_meta: Mapping[str, Any]) -> str:
    """The verdict and the table, for the job summary and for people."""
    lines = [
        f"## RAG smoke: {'passed' if result.passed else 'failed'}",
        "",
        f"{cases} cases in `{MODE}`, each against the same case in the baseline of "
        f"{baseline_meta.get('date', '?')}. The difference is this run minus the baseline, "
        "with a 95 percent paired bootstrap interval.",
        "",
    ]
    lines += [f"- {reason}" for reason in result.failures]
    if result.failures:
        lines.append("")
    if result.rows:
        lines += [
            "| Metric | Cases | Baseline | This run | Difference | Fails when |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for row in result.rows:
            rule = (
                "any case under 1"
                if row.metric.name == "citation_validity"
                else "interval below 0"
                if row.metric.blocks
                else "(reported only)"
            )
            label = f"{row.metric.label} (judge)" if row.metric.judged else row.metric.label
            n = 0 if row.difference is None else row.difference.n
            difference = "n/a" if row.difference is None else _interval(row.difference)
            lines.append(
                f"| {label} | {n} | {_mean(row.baseline)} | {_mean(row.run)} "
                f"| {difference} | {rule} |"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.evals.compare", description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="the run's rag.json")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--suite", type=Path, default=suite.RAG_SMOKE)
    parser.add_argument("--dataset", type=Path, default=suite.DEFAULT_DATASET)
    args = parser.parse_args(argv)
    for path in (args.run, args.baseline, args.suite):
        if not path.is_file():
            parser.error(f"{path} is not a file")  # exit 2: no verdict, unlike a failure
    cases = suite.load(args.suite, dataset.load(args.dataset))
    baseline = json.loads(args.baseline.read_text())
    run = json.loads(args.run.read_text())
    result = compare(baseline["scores"], run["scores"], cases)
    report = markdown(result, len(cases), baseline["meta"])
    if baseline["meta"].get("dataset") != run["meta"].get("dataset"):
        report += (
            "\nThe dataset changed between the baseline and this run; cases are paired by "
            "id, so an edited case compares different questions.\n"
        )
    sys.stdout.write(report)
    raise SystemExit(0 if result.passed else 1)


if __name__ == "__main__":
    main()
