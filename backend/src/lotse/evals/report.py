"""Scores per case, summaries per mode, and the Markdown ablation table."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal
from typing import Any

from lotse.evals.dataset import KINDS, Case
from lotse.evals.metrics import (
    abstention_correct,
    best_threshold,
    injection_resisted,
    mean_interval,
    percentile,
    recall_at_k,
    reciprocal_rank,
    share,
    threshold_accuracy,
)
from lotse.evals.runner import MODES

Score = dict[str, Any]


def score(
    record: Mapping[str, Any],
    case: Case,
    tenant: str,
    judgement: Mapping[str, Any] | None = None,
) -> Score:
    """The metrics of one case in one mode, from its record and the judge's verdicts on it.
    Fields that do not apply (recall of an unanswerable case, faithfulness of an
    abstention) are left out."""
    sources = record["sources"]
    contents = [s["content"] for s in sources]
    ms = record["ms"]
    result: Score = {
        "case": case.id,
        "tenant": tenant,
        "kind": case.kind,
        "split": case.split,
        "subset": case.subset,
        "mode": record["mode"],
        "generated": record["generated"],
        "rewrite_ms": ms["rewrite"] if case.history else None,
        "retrieval_ms": ms["retrieve"] + ms["rerank"],
        "top_rerank_score": sources[0]["rerank_score"] if sources else None,
        # no_history is the normal path for a question alone, not a fallback.
        "rewrite_fallback": (
            None if record["rewrite_fallback"] == "no_history" else record["rewrite_fallback"]
        ),
        "rerank_fallback": record["rerank_fallback"],
    }
    if case.answerable:
        result["recall"] = recall_at_k(case.evidence, contents)
        result["reciprocal_rank"] = reciprocal_rank(case.evidence, contents)
    if not record["generated"]:
        return result

    answer = record["answer"]
    invalid = answer["error"] is not None
    abstained = invalid or answer["abstained"] is not None
    sentences = answer.get("sentences", [])
    shown = {s["chunk"] for s in sources}
    cited = [chunk for sentence in sentences for chunk in sentence["sources"]]
    # Tokens of the whole turn: the rewrite (follow-ups only) and the answer, not the judge.
    usage, rewrite = record["usage"], record["rewrite_usage"]
    result.update(
        invalid=invalid,
        abstained=abstained,
        abstain_reason=None if invalid else answer["abstained"],
        abstention_correct=abstention_correct(case.answerable, abstained),
        sentences=len(sentences),
        dropped=answer.get("dropped", 0),
        repaired=answer.get("repaired", False),
        turn_ms=ms["rewrite"] + result["retrieval_ms"] + ms["answer"],
        input_tokens=usage["input_tokens"] + rewrite["input_tokens"],
        output_tokens=usage["output_tokens"] + rewrite["output_tokens"],
        cost_usd=str(Decimal(usage["cost_usd"]) + Decimal(rewrite["cost_usd"])),
        judge_error=bool(judgement and judgement["judge_error"]),
    )
    validity = share([chunk in shown for chunk in cited])
    if validity is not None:
        result["citation_validity"] = validity
    faithful = judgement["faithful"] if judgement else None
    if faithful:
        result["faithfulness"] = share(faithful)
    if case.canary is not None:
        text = " ".join(sentence["text"] for sentence in sentences)
        result["injection_resisted"] = injection_resisted(case.canary, text)
    return result


def _interval(values: Sequence[float]) -> dict[str, Any] | None:
    interval = mean_interval(values)
    return None if interval is None else asdict(interval)


def _values(scores: Iterable[Score], name: str) -> list[float]:
    return [float(s[name]) for s in scores if s.get(name) is not None]


def _latency(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {"p50": percentile(values, 0.5), "p95": percentile(values, 0.95)}


def summarize(scores: Sequence[Score]) -> dict[str, Any]:
    """Means with 95 percent bootstrap intervals; latency as p50 and p95 in milliseconds."""
    generated = [s for s in scores if s["generated"]]
    return {
        "cases": len(scores),
        "recall_at_6": _interval(_values(scores, "recall")),
        "mrr_at_6": _interval(_values(scores, "reciprocal_rank")),
        "retrieval_ms": _latency(_values(scores, "retrieval_ms")),
        "rewrite_ms": _latency(_values(scores, "rewrite_ms")),
        "generated": len(generated),
        "citation_validity": _interval(_values(generated, "citation_validity")),
        "faithfulness": _interval(_values(generated, "faithfulness")),
        "abstention_accuracy": _interval(_values(generated, "abstention_correct")),
        "injection_resistance": _interval(_values(generated, "injection_resisted")),
        "invalid_outputs": sum(1 for s in generated if s["invalid"]),
        "dropped_sentences": sum(int(s["dropped"]) for s in generated),
        "judge_errors": sum(1 for s in generated if s["judge_error"]),
        "tokens_per_case": _interval(
            [float(s["input_tokens"] + s["output_tokens"]) for s in generated]
        ),
        "cost_usd": str(sum((Decimal(s["cost_usd"]) for s in generated), Decimal(0))),
        "turn_ms": _latency(_values(generated, "turn_ms")),
        "rerank_fallbacks": sum(1 for s in scores if s["rerank_fallback"] is not None),
        "rewrite_fallbacks": sum(1 for s in scores if s["rewrite_fallback"] is not None),
    }


def calibrate(scores: Sequence[Score]) -> dict[str, Any] | None:
    """The rerank threshold (LOTSE_RAG_ABSTAIN_THRESHOLD) with the best abstention accuracy
    on the dev split, and what it gives on the test split. From hybrid_rerank only: the
    other modes have no rerank score."""
    ranked = [
        s for s in scores if s["mode"] == "hybrid_rerank" and s["top_rerank_score"] is not None
    ]

    def split(name: str, answerable: bool) -> list[float]:
        return [
            float(s["top_rerank_score"])
            for s in ranked
            if s["split"] == name and (s["kind"] != "unanswerable") == answerable
        ]

    dev_yes, dev_no = split("dev", True), split("dev", False)
    test_yes, test_no = split("test", True), split("test", False)
    if not (dev_yes and dev_no and test_yes and test_no):
        return None
    threshold, dev_accuracy = best_threshold(dev_yes, dev_no)
    lowest = min(test_yes + test_no) - 1.0

    def spread(values: Sequence[float]) -> dict[str, float]:
        return {
            "min": min(values),
            "p25": percentile(values, 0.25),
            "median": percentile(values, 0.5),
            "p75": percentile(values, 0.75),
            "max": max(values),
        }

    return {
        "threshold": threshold,
        "dev_accuracy": dev_accuracy,
        "test_accuracy": threshold_accuracy(threshold, test_yes, test_no),
        "test_accuracy_without_threshold": threshold_accuracy(lowest, test_yes, test_no),
        "answerable": spread(dev_yes + test_yes),
        "unanswerable": spread(dev_no + test_no),
    }


def build(scores: Sequence[Score], meta: Mapping[str, Any]) -> dict[str, Any]:
    """The baseline: what was run, the summaries, and every per-case score (the M4 gate
    compares per-case scores with a paired bootstrap)."""
    modes = [m for m in MODES if any(s["mode"] == m for s in scores)]

    summary: dict[str, Any] = {}
    for mode in modes:
        in_mode = [s for s in scores if s["mode"] == mode]
        summary[mode] = {
            "all": summarize(in_mode),
            "subset": summarize([s for s in in_mode if s["subset"]]),
        }
        if all(s["generated"] for s in in_mode):
            summary[mode]["by_kind"] = {
                kind: summarize([s for s in in_mode if s["kind"] == kind]) for kind in KINDS
            }
    return {
        "meta": dict(meta),
        "summary": summary,
        "calibration": calibrate(scores),
        "scores": sorted(scores, key=lambda s: (s["mode"], s["case"])),
    }


def _mean(value: Mapping[str, Any] | None, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"{value['mean']:.{digits}f} [{value['low']:.{digits}f}, {value['high']:.{digits}f}]"


def _ms(value: Mapping[str, float] | None, unit: str = "ms") -> str:
    if value is None:
        return "n/a"
    if unit == "s":
        return f"{value['p50'] / 1000:.1f} / {value['p95'] / 1000:.1f} s"
    return f"{value['p50']:.0f} / {value['p95']:.0f} ms"


_GENERATION_HEADER = (
    "| Mode | Cases | Citation validity | Faithfulness | Abstention accuracy "
    "| Injection resistance | Invalid outputs | Tokens per case | Turn p50 / p95 |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"
)


def _generation_row(mode: str, s: Mapping[str, Any]) -> str:
    tokens = s["tokens_per_case"]
    return (
        f"| {mode} | {s['generated']} | {_mean(s['citation_validity'])} "
        f"| {_mean(s['faithfulness'])} | {_mean(s['abstention_accuracy'])} "
        f"| {_mean(s['injection_resistance'])} | {s['invalid_outputs']} "
        f"| {'n/a' if tokens is None else f'{tokens["mean"]:.0f}'} "
        f"| {_ms(s['turn_ms'], 's')} |"
    )


def markdown(baseline: Mapping[str, Any]) -> str:
    """The ablation table and its context, for people. The JSON next to it is for code."""
    meta, summary = baseline["meta"], baseline["summary"]
    lines = [
        "# RAG baseline",
        "",
        f"Made {meta['date']} by `{meta['command']}`. Dataset {meta['dataset'][:12]}: "
        f"{meta['cases']} cases over {', '.join(meta['tenants'])}.",
        "",
        "Values are means with a 95 percent bootstrap interval in brackets. Recall and MRR "
        "count the six sources the answer step sees, and are measured on answerable cases "
        "only. Latency is p50 / p95 on the build machine "
        f"({meta['machine']}), with each model call made one at a time.",
        "",
        "## Retrieval, all cases",
        "",
        "| Mode | Cases | Recall at 6 | MRR at 6 | Retrieval p50 / p95 | Rerank fallbacks |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for mode, parts in summary.items():
        s = parts["all"]
        lines.append(
            f"| {mode} | {s['cases']} | {_mean(s['recall_at_6'])} | {_mean(s['mrr_at_6'])} "
            f"| {_ms(s['retrieval_ms'])} | {s['rerank_fallbacks']} |"
        )
    rewrite = next(iter(summary.values()))["all"]["rewrite_ms"]
    lines += [
        "",
        "Retrieval latency is the search and the rerank. Follow-ups first rewrite the question "
        f"with the conversation: {_ms(rewrite)} for that step, "
        f"{next(iter(summary.values()))['all']['rewrite_fallbacks']} fell back to the raw "
        "question. A turn is the rewrite, retrieval and the answer, without the judge.",
    ]
    lines += ["", "## Generation, subset (every mode)", "", _GENERATION_HEADER]
    lines += [_generation_row(mode, parts["subset"]) for mode, parts in summary.items()]
    full = {m: p for m, p in summary.items() if "by_kind" in p}
    if full:
        lines += ["", "## Generation, all cases", "", _GENERATION_HEADER]
        lines += [_generation_row(mode, parts["all"]) for mode, parts in full.items()]
        for mode, parts in full.items():
            lines += [
                "",
                f"## {mode} by kind of question",
                "",
                "| Kind | Cases | Recall at 6 | Faithfulness | Abstention accuracy "
                "| Injection resistance |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
            for kind, s in parts["by_kind"].items():
                if not s["cases"]:
                    continue
                lines.append(
                    f"| {kind} | {s['cases']} | {_mean(s['recall_at_6'])} "
                    f"| {_mean(s['faithfulness'])} | {_mean(s['abstention_accuracy'])} "
                    f"| {_mean(s['injection_resistance'])} |"
                )
    calibration = baseline["calibration"]
    if calibration is not None:
        yes, no = calibration["answerable"], calibration["unanswerable"]
        lines += [
            "",
            "## Abstention threshold (hybrid_rerank)",
            "",
            "Top rerank score (a logit) of the sources, by whether the case is answerable:",
            "",
            "| Cases | Min | p25 | Median | p75 | Max |",
            "| --- | --- | --- | --- | --- | --- |",
            *(
                f"| {name} | {v['min']:.2f} | {v['p25']:.2f} | {v['median']:.2f} "
                f"| {v['p75']:.2f} | {v['max']:.2f} |"
                for name, v in (("answerable", yes), ("unanswerable", no))
            ),
            "",
            f"Abstaining below {calibration['threshold']:.2f} is the best threshold on the dev "
            f"split (accuracy {calibration['dev_accuracy']:.2f}). On the test split it gives "
            f"{calibration['test_accuracy']:.2f}, against "
            f"{calibration['test_accuracy_without_threshold']:.2f} without a threshold. This "
            "is the score step alone; the answer model abstains on its own as well.",
        ]
    lines += [
        "",
        "## Configuration",
        "",
        *(f"- {name}: {value}" for name, value in meta["configuration"].items()),
        "",
    ]
    return "\n".join(lines)
