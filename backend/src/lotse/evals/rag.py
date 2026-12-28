"""The RAG golden set against real models: `python -m lotse.evals.rag` (see evals/README.md).

Builds its own database (`lotse_eval` by default) the way the tests build `lotse_test`, with
the developer's `.env` credentials, and never touches the application's database. Writes
`rag.json` (every per-case score, for the M4 gate) and `rag.md` (the ablation table).
"""

import argparse
import asyncio
import json
import logging
import os
import platform
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text

from lotse.core import db, storage
from lotse.core.jobs import JobQueue
from lotse.evals import dataset, report, suite
from lotse.evals.judge import JUDGE_PROMPT
from lotse.evals.runner import (
    MODES,
    Cache,
    Deps,
    EvalError,
    Mode,
    RecordingLedger,
    RunConfig,
    add_tenant,
    cache_key,
    ingest,
    judge_record,
    judgeable,
    record_key,
    rewrite_case,
    rewrite_key,
    run_case,
    warm_up,
)
from lotse.llm.client import OpenAICompatibleClient
from lotse.llm.embeddings import open_embeddings
from lotse.llm.gateway import Gateway
from lotse.llm.prompts import REQUIRED, Prompts
from lotse.llm.rerank import CrossEncoder, LocalReranker
from lotse.llm.tiers import TierConfig
from lotse.modules.documents.service import SEARCH_K
from lotse.modules.ingestion.chunk import OVERLAP_TOKENS, TARGET_TOKENS
from lotse.modules.rag.service import REWRITE_PROMPT
from lotse.settings import MigrationSettings, Settings

log = logging.getLogger(__name__)

_DATABASE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _with_database(url: str, name: str) -> str:
    return make_url(url).set(database=name).render_as_string(hide_password=False)


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m lotse.evals.rag", description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("evals/datasets/rag"))
    parser.add_argument(
        "--out",
        type=Path,
        help="where rag.json and rag.md go: evals/baselines, or evals/.runs/SUITE with --cases",
    )
    parser.add_argument("--cache", type=Path, default=Path("evals/.cache/rag"))
    parser.add_argument("--database", default="lotse_eval")
    parser.add_argument("--alembic", type=Path, default=Path("backend/alembic.ini"))
    parser.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    parser.add_argument(
        "--generate-all",
        nargs="*",
        choices=MODES,
        default=["hybrid_rerank"],
        help="modes that answer and judge every case; the others answer the subset only",
    )
    parser.add_argument("--no-generate", action="store_true", help="retrieval metrics only")
    parser.add_argument("--limit", type=int, help="the first N cases per tenant (smoke run)")
    parser.add_argument(
        "--cases",
        type=Path,
        help="a suite file (evals/suites/): run only its cases, e.g. for the regression gate",
    )
    args = parser.parse_args(argv)
    if not _DATABASE.fullmatch(args.database):
        parser.error("--database must be a plain lower-case identifier")
    if args.out is None:
        # A run of a suite never replaces the stored baseline by default.
        args.out = Path("evals/.runs") / args.cases.stem if args.cases else Path("evals/baselines")
    return args


def chosen(tenant: dataset.Tenant, limit: int | None, ids: set[str] | None) -> list[dataset.Case]:
    """The tenant's cases this run covers. The corpus and the dataset fingerprint stay whole,
    so a run of a few cases reuses the cache of a full one."""
    cases = [c for c in tenant.cases if ids is None or c.id in ids]
    return cases[:limit]


async def recreate_database(server_url: str, name: str) -> None:
    """Drop and create `name` as the superuser. Nothing else connects to it."""
    engine = db.create_engine(server_url).execution_options(isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            await connection.execute(text(f"CREATE DATABASE {name}"))
    finally:
        await engine.dispose()


def machine() -> str:
    """CPUs, architecture and CPU model: llama.cpp's results can differ between CPUs."""
    described = f"{os.cpu_count()} CPUs, {platform.machine()}"
    cpuinfo = Path("/proc/cpuinfo")  # Linux only; elsewhere the count and architecture
    if cpuinfo.is_file():
        for line in cpuinfo.read_text().splitlines():
            if line.startswith("model name"):
                return f"{described}, {line.partition(':')[2].strip()}"
    return described


def _file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


async def evaluate(
    settings: Settings,
    admin_url: str,
    tenants: list[dataset.Tenant],
    args: argparse.Namespace,
) -> list[report.Score]:
    prompts = Prompts.load(settings.prompts_dir, required=(*REQUIRED, JUDGE_PROMPT))
    reranker = None
    reranker_digest = None
    if settings.rerank_model_dir is not None:
        encoder = await asyncio.to_thread(
            CrossEncoder,
            settings.rerank_model_dir,
            max_tokens=settings.rerank_max_tokens,
            threads=settings.rerank_threads,
        )
        reranker = LocalReranker(encoder)
        reranker_digest = _file_digest(settings.rerank_model_dir / "model.onnx")
    elif "hybrid_rerank" in args.modes:
        raise EvalError("hybrid_rerank needs LOTSE_RERANK_MODEL_DIR (make models)")

    config = RunConfig(
        history_turns=settings.rag_history_turns,
        rewrite_seconds=settings.rag_rewrite_seconds,
        rerank_keep=settings.rag_rerank_keep,
        rerank_candidates=settings.rag_rerank_candidates,
        rerank_seconds=settings.rag_rerank_seconds,
    )
    # Everything a cached result depends on besides its case and mode.
    depends_on = {
        "dataset": dataset.fingerprint(tenants),
        "config": config,
        "tiers": {tier: [t.model_dump() for t in ts] for tier, ts in settings.llm_tiers.items()},
        "embed": [
            settings.embed_model,
            settings.embed_document_prefix,
            settings.embed_query_prefix,
        ],
        "reranker": [reranker_digest, settings.rerank_max_tokens],
        # The judge prompt is left out: answers do not depend on it (judgements do, below).
        "prompts": {
            name: prompts.get(name).hash for name in sorted(prompts.names() - {JUDGE_PROMPT})
        },
        "search_k": SEARCH_K,
        "chunking": [TARGET_TOKENS, OVERLAP_TOKENS],
    }
    rewrite_prompt = prompts.get(REWRITE_PROMPT).hash
    cache = Cache(args.cache)

    admin = db.create_engine(admin_url)
    engine = db.create_engine(settings.database_url)
    platform_db = await db.PlatformDB.connect(settings.platform_database_url)
    clients = {
        name: OpenAICompatibleClient(
            provider.base_url, api_key=provider.api_key, timeout=provider.timeout_seconds
        )
        for name, provider in settings.llm_providers.items()
    }
    ledger = RecordingLedger()
    scores: list[report.Score] = []
    try:
        objects = storage.ObjectStore(storage.create_client(settings), settings.s3_bucket)
        await objects.ensure_bucket()
        async with open_embeddings(settings) as embeddings:
            deps = Deps(
                sessions=db.create_session_factory(engine),
                jobs=JobQueue(platform_db, "eval-runner"),
                objects=objects,
                embeddings=embeddings,
                gateway=Gateway(clients, TierConfig.from_settings(settings), ledger),
                ledger=ledger,
                prompts=prompts,
                reranker=reranker,
            )
            principals = {}
            for tenant in tenants:
                principals[tenant.slug] = await add_tenant(admin, tenant.slug)
                jobs = await ingest(deps, principals[tenant.slug], tenant)
                log.info(
                    "ingested %s: %d documents, %d jobs", tenant.slug, len(tenant.documents), jobs
                )
            rewrites = {}
            warm = False
            for tenant in tenants:
                for case in chosen(tenant, args.limit, args.ids):
                    key = rewrite_key(depends_on, rewrite_prompt, case)
                    rewrite = cache.get(key)
                    if rewrite is None:
                        if case.history and not warm:
                            await warm_up(deps, principals[tenant.slug], case)
                            warm = True
                        rewrite = await rewrite_case(deps, config, principals[tenant.slug], case)
                        cache.put(key, rewrite)
                    rewrites[case.id] = rewrite
            plan: list[tuple[Mode, dataset.Tenant, dataset.Case, bool]] = [
                (
                    mode,
                    tenant,
                    case,
                    not args.no_generate and (mode in args.generate_all or case.subset),
                )
                for mode in args.modes
                for tenant in tenants
                for case in chosen(tenant, args.limit, args.ids)
            ]
            records: list[tuple[str, dataset.Tenant, dataset.Case, dict[str, Any]]] = []
            for number, (mode, tenant, case, generate) in enumerate(plan, start=1):
                rewrite = rewrites[case.id]
                key = record_key(depends_on, case, mode, rewrite, generate=generate)
                record = cache.get(key)
                cached = record is not None
                if record is None:
                    record = await run_case(
                        deps,
                        config,
                        principals[tenant.slug],
                        case,
                        mode,
                        rewrite,
                        generate=generate,
                    )
                    cache.put(key, record)
                records.append((key, tenant, case, record))
                log.info(
                    "%d/%d %s %s%s %s",
                    number,
                    len(plan),
                    mode,
                    case.id,
                    " (cached)" if cached else "",
                    json.dumps(record["ms"]),
                )
            # Judged after every answer is made, so the answer and judge models are not
            # loaded in turn for each case.
            judged_by = {
                "prompt": prompts.get(JUDGE_PROMPT).hash,
                "tier": [t.model_dump() for t in settings.llm_tiers["judge"]],
            }
            for number, (key, tenant, case, record) in enumerate(records, start=1):
                judgement = None
                if judgeable(record):
                    judge_key = cache_key(record=key, **judged_by)
                    judgement = cache.get(judge_key)
                    if judgement is None:
                        judgement = await judge_record(deps, principals[tenant.slug], record)
                        cache.put(judge_key, judgement)
                        log.info(
                            "judged %d/%d %s %d ms", number, len(records), case.id, judgement["ms"]
                        )
                scores.append(report.score(record, case, tenant.slug, judgement))
    finally:
        for client in clients.values():
            await client.aclose()
        if reranker is not None:
            reranker.close()
        await platform_db.close()
        await engine.dispose()
        await admin.dispose()
    return scores


def main(argv: Sequence[str] | None = None) -> None:
    args = arguments(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stderr)
    log.setLevel(logging.INFO)

    settings = Settings()
    if make_url(settings.database_url).database == args.database:
        raise SystemExit(f"--database {args.database} is the application's database")
    settings = settings.model_copy(
        update={
            "database_url": _with_database(settings.database_url, args.database),
            "platform_database_url": _with_database(settings.platform_database_url, args.database),
        }
    )
    superuser = MigrationSettings().migrations_database_url
    tenants = dataset.load(args.dataset)
    args.ids = set(suite.load(args.cases, tenants)) if args.cases else None

    asyncio.run(recreate_database(_with_database(superuser, "postgres"), args.database))
    admin_url = _with_database(superuser, args.database)
    os.environ["LOTSE_MIGRATIONS_DATABASE_URL"] = admin_url  # read by alembic/env.py
    command.upgrade(Config(str(args.alembic)), "head")

    scores = asyncio.run(evaluate(settings, admin_url, tenants, args))
    meta: dict[str, Any] = {
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
        "command": " ".join(["python -m lotse.evals.rag", *(argv or sys.argv[1:])]),
        "dataset": dataset.fingerprint(tenants),
        "cases": sum(len(chosen(t, args.limit, args.ids)) for t in tenants),
        "suite": args.cases.stem if args.cases else None,
        "tenants": [t.slug for t in tenants],
        "machine": machine(),
        "configuration": {
            "tiers": ", ".join(
                f"{tier} {'/'.join(t.model for t in targets)}"
                for tier, targets in settings.llm_tiers.items()
            ),
            "embeddings": settings.embed_model,
            "reranker": (
                f"{settings.rerank_model_dir} (keep {settings.rag_rerank_keep} of "
                f"{settings.rag_rerank_candidates}, {settings.rag_rerank_seconds} s budget)"
            ),
            "retrieval": f"{SEARCH_K} candidates per retriever, RRF",
            "chunking": f"{TARGET_TOKENS} tokens, {OVERLAP_TOKENS} overlap",
            "history turns for the rewrite": settings.rag_history_turns,
            "rewrite budget": f"{settings.rag_rewrite_seconds} s",
            "abstain threshold": "none (calibrated above, not applied)",
        },
    }
    baseline = report.build(scores, meta)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "rag.json").write_text(json.dumps(baseline, indent=1) + "\n")
    (args.out / "rag.md").write_text(report.markdown(baseline))
    log.info("wrote %s and %s", args.out / "rag.json", args.out / "rag.md")


if __name__ == "__main__":
    main()
