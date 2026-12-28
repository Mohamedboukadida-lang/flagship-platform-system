"""Candidate test cases promoted from traces, as golden-set lines (M4 slice 5).

`python -m lotse.evals.candidates export --tenant acme` prints one line per candidate of
`acme` that is not in the golden set yet, ready to append to `evals/datasets/rag/acme.jsonl`
after review. Only a tenant with a synthetic corpus in the dataset can be exported: a real
tenant's candidates hold its content and stay in its database.

Each line is a draft. The cited passages become its evidence, if they still occur in the
tenant's corpus; without passages (the turn failed before it answered) it is unanswerable.
Check the kind, shorten the evidence to the fact that answers the question, and choose the
split. Notes and failure codes go to stderr.

Connects as the superuser (`LOTSE_MIGRATIONS_DATABASE_URL`), as the seed does: a demo tenant
is named by its slug, and slugs live in a platform table. The query names the tenant.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from lotse.core import db
from lotse.evals import dataset
from lotse.evals.metrics import normalize
from lotse.settings import MigrationSettings

DEFAULT_DATASET = Path("evals/datasets/rag")


class NotADemoTenant(Exception):
    """The tenant has no synthetic corpus in the dataset."""


@dataclass(frozen=True)
class Exported:
    cases: list[dataset.Case]
    notes: list[str]  # one per candidate: exported, skipped, and why


def case_id(slug: str, candidate_id: Any) -> str:
    return f"{slug}-candidate-{str(candidate_id).replace('-', '')}"


def to_cases(tenant: dataset.Tenant, candidates: Sequence[dict[str, Any]]) -> Exported:
    """Golden-set lines for the candidates that are not in `tenant`'s cases yet."""
    corpus = normalize(" ".join(d.data.decode() for d in tenant.documents))
    known = {c.id for c in tenant.cases}
    cases, notes = [], []
    for candidate in candidates:
        cid = case_id(tenant.slug, candidate["id"])
        about = f"{cid} ({candidate['failure_code']}, note: {candidate['note'] or '-'})"
        if cid in known:
            notes.append(f"{about}: already in the golden set")
            continue
        passages = [p["text"] for p in candidate["passages"]]
        evidence = tuple(p for p in passages if normalize(p) in corpus)
        if passages and not evidence:
            notes.append(f"{about}: skipped, no cited passage is in the corpus any more")
            continue
        missing = len(passages) - len(evidence)
        cases.append(
            dataset.Case(
                id=cid,
                kind="factoid" if evidence else "unanswerable",
                split="dev",
                subset=False,
                question=candidate["question"],
                evidence=evidence,
            )
        )
        dropped = f", {missing} passage(s) no longer in the corpus" if missing else ""
        notes.append(f"{about}: exported as {cases[-1].kind}{dropped}")
    return Exported(cases, notes)


def lines(exported: Exported) -> list[str]:
    """The cases as lines of a tenant's `.jsonl`."""
    return [case.model_dump_json(exclude_defaults=True) + "\n" for case in exported.cases]


async def read_candidates(engine: AsyncEngine, slug: str) -> list[dict[str, Any]]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT c.id, c.failure_code, c.question, c.passages::text AS passages, c.note "
                "FROM eval_candidates c JOIN tenants t ON t.id = c.tenant_id "
                "WHERE t.slug = :slug ORDER BY c.created_at, c.id"
            ),
            {"slug": slug},
        )
        return [{**r._asdict(), "passages": json.loads(r.passages)} for r in rows]


async def export(engine: AsyncEngine, slug: str, root: Path = DEFAULT_DATASET) -> Exported:
    """The tenant's candidates as golden-set lines; only for a tenant of the dataset."""
    tenant = next((t for t in dataset.load(root) if t.slug == slug), None)
    if tenant is None:
        raise NotADemoTenant(f"{slug} has no synthetic corpus under {root / 'corpus'}")
    return to_cases(tenant, await read_candidates(engine, slug))


async def _main(slug: str, root: Path) -> Exported:
    engine = db.create_engine(MigrationSettings().migrations_database_url)
    try:
        return await export(engine, slug, root)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.evals.candidates")
    parser.add_argument("command", choices=["export"])
    parser.add_argument("--tenant", required=True, help="a demo tenant's slug, e.g. acme")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    args = parser.parse_args(argv)
    try:
        exported = asyncio.run(_main(args.tenant, args.dataset))
    except NotADemoTenant as exc:
        parser.exit(2, f"{exc}\n")
    sys.stdout.writelines(lines(exported))
    for note in exported.notes:
        sys.stderr.write(note + "\n")


if __name__ == "__main__":
    main()
