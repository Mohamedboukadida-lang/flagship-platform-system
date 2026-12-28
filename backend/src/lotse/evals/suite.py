"""Fixed sets of golden cases for the regression gate (M4, spec section 13).

`python -m lotse.evals.suite write` picks the RAG smoke set and writes it to
`evals/suites/rag-smoke.json`. It is written once and then kept: a fixed list, so cases added
to the dataset later (promoted candidates, say) do not change what the gate runs. Pick again
only on purpose, and measure the baseline again with it.

The pick: cases of the test split (dev tunes settings), stratified by tenant and kind. Each
stratum gets its share of the size, at least one case, and the largest remainders round it
up; within a stratum the cases are taken in the order of a hash of their ids, which is fixed
and does not favour the first ones written.
"""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from lotse.evals import dataset

DEFAULT_DATASET = Path("evals/datasets/rag")
RAG_SMOKE = Path("evals/suites/rag-smoke.json")
SMOKE_SIZE = 25


class SuiteError(Exception):
    """The suite file does not fit the dataset."""


def _order(case: dataset.Case) -> str:
    return sha256(case.id.encode()).hexdigest()


def allocate(sizes: Sequence[int], total: int) -> list[int]:
    """How many of `total` each stratum gets: its share by size, at least one, rounded by
    largest remainder (ties to the earlier stratum), never more than it holds."""
    if not len(sizes) <= total <= sum(sizes):
        raise ValueError("need at least one case per stratum and no more than they hold")
    quotas = [total * n / sum(sizes) for n in sizes]
    counts = [max(1, int(q)) for q in quotas]
    while sum(counts) < total:  # the stratum furthest below its share gets one more
        i = max(
            (i for i in range(len(sizes)) if counts[i] < sizes[i]),
            key=lambda i: (quotas[i] - counts[i], -i),
        )
        counts[i] += 1
    while sum(counts) > total:  # minimums overshot: the one furthest above its share gives
        i = min(
            (i for i in range(len(sizes)) if counts[i] > 1),
            key=lambda i: (quotas[i] - counts[i], i),
        )
        counts[i] -= 1
    return counts


def select(tenants: Sequence[dataset.Tenant], size: int, split: str = "test") -> list[str]:
    """`size` case ids of `split`, stratified by tenant and kind, in dataset order."""
    strata: dict[tuple[str, str], list[dataset.Case]] = {}
    for tenant in tenants:
        for kind in dataset.KINDS:
            cases = [c for c in tenant.cases if c.split == split and c.kind == kind]
            if cases:
                strata[tenant.slug, kind] = cases
    counts = allocate([len(cases) for cases in strata.values()], size)
    chosen = {
        c.id
        for cases, n in zip(strata.values(), counts, strict=True)
        for c in sorted(cases, key=_order)[:n]
    }
    return [c.id for tenant in tenants for c in tenant.cases if c.id in chosen]


def load(path: Path, tenants: Sequence[dataset.Tenant]) -> list[str]:
    """The suite's case ids, each checked against the dataset."""
    ids = json.loads(path.read_text())["cases"]
    known = {c.id for t in tenants for c in t.cases}
    missing = [i for i in ids if i not in known]
    if missing:
        raise SuiteError(f"{path}: not in the dataset: {', '.join(missing)}")
    if len(set(ids)) != len(ids):
        raise SuiteError(f"{path}: a case is listed twice")
    return list(ids)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.evals.suite", description=__doc__)
    parser.add_argument("command", choices=["write"])
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--out", type=Path, default=RAG_SMOKE)
    parser.add_argument("--size", type=int, default=SMOKE_SIZE)
    args = parser.parse_args(argv)
    tenants = dataset.load(args.dataset)
    suite = {
        "name": args.out.stem,
        "about": "Fixed RAG smoke set for the regression gate (python -m lotse.evals.suite)",
        "split": "test",
        "cases": select(tenants, args.size),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(suite, indent=1) + "\n")


if __name__ == "__main__":
    main()
