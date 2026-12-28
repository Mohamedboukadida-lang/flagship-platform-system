"""Exporting candidate test cases as golden-set lines (M4 slice 5)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, storage
from lotse.core.ids import new_id
from lotse.evals import candidates, dataset
from lotse.evals.report import score
from lotse.evals.runner import add_tenant, ingest, rewrite_case, run_case
from lotse.llm.fake import FakeChatClient
from lotse.settings import Settings

from ..conftest import ADMIN_PASSWORD, dsn
from .test_eval_runner import CONFIG, make_deps, reply, write_dataset

PASSAGE = "Staff receive 28 days of leave."  # a chunk of the alpha corpus, as promote stores it
QUESTION = "How many days of leave do staff receive?"


async def candidate(
    admin: asyncpg.Connection,
    tenant: UUID,
    n: int,
    failure: str,
    passages: list[str],
    note: str = "",
) -> UUID:
    cid = new_id()
    await admin.execute(
        "INSERT INTO eval_candidates (id, tenant_id, trace_id, failure_code, question, passages, "
        "note, created_at) VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)",
        cid,
        tenant,
        f"{n:032x}",
        failure,
        QUESTION if passages else "Can I bring a dog?",
        json.dumps([{"document_id": "d", "chunk_id": "c", "text": p} for p in passages]),
        note,
        datetime(2026, 12, 27, tzinfo=UTC) + timedelta(minutes=n),
    )
    return cid


async def test_an_exported_line_loads_and_runs_in_the_harness(
    tmp_path: Path,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    database: str,
    admin: asyncpg.Connection,
) -> None:
    root = write_dataset(tmp_path)
    superuser = db.create_engine(dsn("postgres", ADMIN_PASSWORD, database, "postgresql+asyncpg"))
    platform = await db.PlatformDB.connect(settings.platform_database_url)
    try:
        alpha = await add_tenant(superuser, "alpha")
        beta = await add_tenant(superuser, "beta")
        missed = await candidate(admin, alpha.tenant_id, 1, "RETRIEVAL_MISS", [PASSAGE], "leave")
        failed = await candidate(admin, alpha.tenant_id, 2, "PROVIDER_ERROR", [])
        stale = await candidate(admin, alpha.tenant_id, 3, "UNSUPPORTED_CLAIM", ["Old text."])
        await candidate(admin, beta.tenant_id, 4, "PROVIDER_ERROR", [])

        exported = await candidates.export(superuser, "alpha", root)
        assert [c.id for c in exported.cases] == [
            candidates.case_id("alpha", missed),
            candidates.case_id("alpha", failed),
        ]
        assert exported.notes == [
            f"{candidates.case_id('alpha', missed)} (RETRIEVAL_MISS, note: leave): "
            "exported as factoid",
            f"{candidates.case_id('alpha', failed)} (PROVIDER_ERROR, note: -): "
            "exported as unanswerable",
            f"{candidates.case_id('alpha', stale)} (UNSUPPORTED_CLAIM, note: -): skipped, "
            "no cited passage is in the corpus any more",
        ]
        with (root / "alpha.jsonl").open("a") as cases_file:
            cases_file.writelines(candidates.lines(exported))

        # The golden-set loader takes the lines, and exporting again adds nothing.
        tenant = next(t for t in dataset.load(root) if t.slug == "alpha")
        case = next(c for c in tenant.cases if c.id == candidates.case_id("alpha", missed))
        assert (case.kind, case.evidence, case.question) == ("factoid", (PASSAGE,), QUESTION)
        again = await candidates.export(superuser, "alpha", root)
        assert again.cases == []
        assert all(n.endswith("already in the golden set") for n in again.notes[:2])

        objects = storage.ObjectStore(storage.create_client(settings), settings.s3_bucket)
        await objects.ensure_bucket()
        deps = make_deps(sessions, platform, objects, FakeChatClient(default=reply))
        assert await ingest(deps, alpha, tenant) == len(tenant.documents)
        rewritten = await rewrite_case(deps, CONFIG, alpha, case)
        record = await run_case(
            deps, CONFIG, alpha, case, "hybrid_rerank", rewritten, generate=True
        )
    finally:
        await platform.close()
        await superuser.dispose()
    assert score(record, case, "alpha", None)["recall"] == 1.0


@pytest.mark.parametrize("slug", ["tenant-a", "..", "corpus"])
async def test_only_a_tenant_with_a_synthetic_corpus_is_exported(
    tmp_path: Path, database: str, slug: str
) -> None:
    root = write_dataset(tmp_path)
    superuser = db.create_engine(dsn("postgres", ADMIN_PASSWORD, database, "postgresql+asyncpg"))
    try:
        with pytest.raises(candidates.NotADemoTenant):
            await candidates.export(superuser, slug, root)
    finally:
        await superuser.dispose()
