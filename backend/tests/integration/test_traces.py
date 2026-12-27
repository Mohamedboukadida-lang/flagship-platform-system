"""The trace store against Postgres: what the API stores, outages, and retention."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, spans, traces, tracing
from lotse.core.resources import Resources
from lotse.settings import Settings

from ..conftest import FailingCommits, Jwks, World

CANARY = "Secretcanary"


def auth(jwks: Jwks, sub: str = "sub-adam", tenant: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {jwks.token(sub)}", "X-Tenant": tenant}


async def stored(admin: asyncpg.Connection, minimum: int = 1) -> list[asyncpg.Record]:
    """The stored spans, once there are `minimum`. The app's writer flushes every 2 s, so
    poll; fails after 10 s."""
    rows: list[asyncpg.Record] = []
    for _ in range(200):
        rows = await admin.fetch("SELECT * FROM spans ORDER BY started_at")
        if len(rows) >= minimum:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError(f"{len(rows)} spans stored, expected {minimum}")


async def test_a_request_is_stored_with_its_tenant_route_and_no_url(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, admin: asyncpg.Connection, world: World
) -> None:
    response = await client.get(
        f"/v1/collections?cursor={CANARY}",
        headers={**auth(jwks), "User-Agent": f"agent {CANARY}"},
    )
    assert response.status_code == 422  # the cursor is no UUID; still a traced request
    [row] = await stored(admin)
    assert row["tenant_id"] == world.tenant_a
    assert (row["kind"], row["name"]) == ("server", "GET /v1/collections")
    assert row["parent_span_id"] is None
    assert row["trace_id"] == response.json()["trace_id"]
    attributes = json.loads(row["attributes"])
    assert attributes["http.route"] == "/v1/collections"
    assert attributes["http.status_code"] == 422
    assert CANARY not in json.dumps(dict(row), default=str)
    assert "net.peer.ip" not in attributes


async def test_a_request_without_a_tenant_is_not_stored(
    app: FastAPI, client: httpx.AsyncClient, admin: asyncpg.Connection, world: World
) -> None:
    assert (await client.get("/v1/collections")).status_code == 401
    await app.state.resources.trace_writer.flush()
    assert await admin.fetchval("SELECT count(*) FROM spans") == 0


async def test_a_clients_trace_context_is_ignored(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, admin: asyncpg.Connection, world: World
) -> None:
    forged = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"
    response = await client.get("/v1/collections", headers={**auth(jwks), "traceparent": forged})
    assert response.status_code == 200
    [row] = await stored(admin)
    assert row["trace_id"] != "ab" * 16
    assert row["parent_span_id"] is None


async def test_a_failing_store_never_fails_a_request(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    admin: asyncpg.Connection,
    world: World,
    failing: FailingCommits,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await failing.on("spans")
    writer = app.state.resources.trace_writer
    response = await client.get(f"/v1/collections?limit=5&x={CANARY}", headers=auth(jwks))
    assert response.status_code == 200
    await writer.flush()
    assert writer.failed >= 1
    assert await admin.fetchval("SELECT count(*) FROM spans") == 0
    [line] = [r for r in caplog.records if r.getMessage() == "spans not stored"]
    assert line.levelno == logging.WARNING
    assert line.__dict__["tenant_id"] == str(world.tenant_a)
    assert line.__dict__["spans"] >= 1
    assert CANARY not in caplog.text

    # Back up: the next spans are stored again.
    await failing.off("spans")
    assert (await client.get("/v1/collections", headers=auth(jwks))).status_code == 200
    assert len(await stored(admin)) == 1


async def test_a_database_that_is_down_costs_only_the_spans(
    settings: Settings, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    down = settings.database_url.replace("127.0.0.1:5432", "127.0.0.1:9")
    assert down != settings.database_url
    engine = db.create_engine(down)
    provider = TracerProvider()
    buffer = traces.SpanBuffer()
    buffer.install(provider)
    writer = traces.TraceWriter(db.create_session_factory(engine), buffer)
    try:
        attributes = {tracing.TENANT_ID: str(world.tenant_a)}
        with provider.get_tracer("test").start_as_current_span("work", attributes=attributes):
            pass
        await writer.flush()  # does not raise
    finally:
        await engine.dispose()
    assert (writer.failed, writer.written, len(buffer)) == (1, 0, 0)
    assert "spans not stored" in caplog.text


def old_and_new(world: World, now: datetime) -> list[dict[str, Any]]:
    ages = [(world.tenant_a, 8), (world.tenant_a, 1), (world.tenant_b, 30), (world.tenant_b, 6)]
    return [
        {"tenant": tenant, "trace": f"{i:032x}", "at": now - timedelta(days=days)}
        for i, (tenant, days) in enumerate(ages)
    ]


async def test_retention_deletes_only_spans_older_than_the_period_in_every_tenant(
    admin: asyncpg.Connection, settings: Settings, world: World
) -> None:
    now = datetime.now(UTC)
    for span in old_and_new(world, now):
        await admin.execute(
            "INSERT INTO spans (tenant_id, trace_id, span_id, name, kind, started_at, "
            "duration_ms, status) VALUES ($1, $2, $3, 'work', 'internal', $4, 1, 'unset')",
            span["tenant"],
            span["trace"],
            "0" * 15 + "1",
            span["at"],
        )
    platform = await db.PlatformDB.connect(settings.platform_database_url)
    try:
        assert await traces.prune(platform, 7, now) == 2
        assert await traces.prune(platform, 7, now) == 0
    finally:
        await platform.close()
    left = await admin.fetch("SELECT tenant_id, started_at FROM spans ORDER BY started_at")
    assert [(r["tenant_id"], (now - r["started_at"]).days) for r in left] == [
        (world.tenant_b, 6),
        (world.tenant_a, 1),
    ]


async def test_the_app_flushes_its_last_spans_when_it_stops(
    settings: Settings, admin: asyncpg.Connection, world: World
) -> None:
    resources = Resources(settings)
    await resources.start()
    with spans.span("last words", {tracing.TENANT_ID: str(world.tenant_a)}):
        pass
    await resources.stop()  # before the writer's next tick
    rows = await admin.fetch("SELECT name FROM spans")
    assert [r["name"] for r in rows] == ["last words"]


async def test_a_turns_trace_is_stored_as_one_tree(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, world: World
) -> None:
    with spans.span("chat.turn", {tracing.TENANT_ID: str(world.tenant_a)}):
        with spans.span("rag.retrieve"), spans.span("llm.embed"):
            pass
        with spans.span("rag.answer"):
            pass
    await traces.TraceWriter(sessions).flush()
    rows = await admin.fetch("SELECT * FROM spans")
    names = {r["span_id"]: r["name"] for r in rows}
    assert {r["name"]: names.get(r["parent_span_id"]) for r in rows} == {
        "chat.turn": None,
        "rag.retrieve": "chat.turn",
        "llm.embed": "rag.retrieve",
        "rag.answer": "chat.turn",
    }
    assert {r["tenant_id"] for r in rows} == {world.tenant_a}
    assert len({r["trace_id"] for r in rows}) == 1
