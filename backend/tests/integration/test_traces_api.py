"""The traces API (M4 slice 4): lists, one trace, filters, pages, permissions, tenancy."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from lotse.core import spans, tracing
from lotse.core.ids import new_id
from lotse.modules.traces import service

from ..conftest import Jwks, World

T0 = datetime(2026, 12, 27, 12, tzinfo=UTC)
REQUEST = "POST /v1/chat/threads/{thread_id}/messages"


def auth(jwks: Jwks, sub: str = "sub-alice", tenant: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {jwks.token(sub)}", "X-Tenant": tenant}


class Store:
    """Writes span rows as the trace writer would, with times and codes chosen by the test."""

    def __init__(self, admin: asyncpg.Connection) -> None:
        self.admin = admin
        self.count = 0

    async def span(
        self,
        tenant: UUID,
        trace: str,
        name: str,
        *,
        parent: str | None = None,
        start_ms: float = 0,
        duration_ms: float = 10,
        failure_code: str | None = None,
        attributes: dict[str, Any] | None = None,
        events: list[dict[str, Any]] | None = None,
        at: datetime = T0,
    ) -> str:
        self.count += 1
        span_id = f"{self.count:016x}"
        await self.admin.execute(
            "INSERT INTO spans (tenant_id, trace_id, span_id, parent_span_id, name, kind, "
            "started_at, duration_ms, status, failure_code, attributes, events) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
            tenant,
            trace,
            span_id,
            parent,
            name,
            "server" if parent is None else "internal",
            at + timedelta(milliseconds=start_ms),
            duration_ms,
            "error" if failure_code else "unset",
            failure_code,
            json.dumps(attributes or {}),
            json.dumps(events or []),
        )
        return span_id

    async def turn(
        self,
        tenant: UUID,
        trace: str,
        *,
        at: datetime = T0,
        abstained: str | None = None,
        top_score: float = 4.0,
        provider_error: bool = False,
        question: UUID | None = None,
    ) -> dict[str, str]:
        """A chat turn's tree: request, turn, rerank, answer, model call, citation check."""
        ids = {"request": await self.span(tenant, trace, REQUEST, at=at, duration_ms=30)}
        ids["turn"] = await self.span(
            tenant,
            trace,
            "chat.turn",
            parent=ids["request"],
            start_ms=20,
            duration_ms=900,
            failure_code="provider_error" if provider_error else None,
            attributes={tracing.MESSAGE_ID: str(question)} if question else {},
            at=at,
        )
        ids["rerank"] = await self.span(
            tenant,
            trace,
            "rag.rerank",
            parent=ids["turn"],
            start_ms=100,
            duration_ms=50,
            attributes={tracing.RAG_TOP_SCORE: top_score},
            at=at,
        )
        ids["answer"] = await self.span(
            tenant,
            trace,
            "rag.answer",
            parent=ids["turn"],
            start_ms=200,
            duration_ms=700,
            attributes={tracing.RAG_ABSTAINED: abstained} if abstained else {},
            at=at,
        )
        ids["call"] = await self.span(
            tenant,
            trace,
            "llm.complete",
            parent=ids["answer"],
            start_ms=210,
            duration_ms=600,
            failure_code="provider_error" if provider_error else None,
            attributes={
                tracing.PURPOSE: "rag.answer",
                tracing.GEN_AI_INPUT_TOKENS: 1200,
                tracing.GEN_AI_OUTPUT_TOKENS: 80,
                tracing.COST_USD: 0.25,
            },
            events=[{"name": "llm.target_failed", "offset_ms": 5.0, "attributes": {}}],
            at=at,
        )
        return ids


@pytest.fixture
def store(admin: asyncpg.Connection) -> Store:
    return Store(admin)


def trace_id(n: int) -> str:
    return f"{n:032x}"


async def test_the_list_shows_each_trace_with_its_failures_newest_first(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store
) -> None:
    await store.turn(world.tenant_a, trace_id(1), at=T0)
    ids = await store.turn(
        world.tenant_a, trace_id(2), at=T0 + timedelta(minutes=1), abstained="no_candidates"
    )
    response = await client.get("/v1/traces", headers=auth(jwks))
    assert response.status_code == 200
    page = response.json()
    assert page["next_cursor"] is None
    newest, oldest = page["items"]
    assert (newest["trace_id"], oldest["trace_id"]) == (trace_id(2), trace_id(1))
    assert newest == {
        "trace_id": trace_id(2),
        "name": REQUEST,
        "started_at": "2026-12-27T12:01:00Z",
        "duration_ms": 920.0,
        "span_count": 5,
        "status": "unset",
        "purposes": ["rag.answer"],
        "failures": [{"code": "RETRIEVAL_MISS", "span_id": ids["rerank"]}],
        "first_failure": {"code": "RETRIEVAL_MISS", "span_id": ids["rerank"]},
        "input_tokens": 1200,
        "output_tokens": 80,
        "cost_usd": 0.25,
    }
    assert oldest["failures"] == []
    assert oldest["first_failure"] is None


async def test_one_trace_has_its_spans_with_offsets_tokens_cost_and_marks(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store
) -> None:
    ids = await store.turn(world.tenant_a, trace_id(1), provider_error=True)
    response = await client.get(f"/v1/traces/{trace_id(1)}", headers=auth(jwks))
    assert response.status_code == 200
    trace = response.json()
    assert trace["status"] == "error"
    assert trace["truncated"] is False
    assert trace["first_failure"] == {"code": "PROVIDER_ERROR", "span_id": ids["call"]}
    by_name = {s["name"]: s for s in trace["spans"]}
    assert [s["name"] for s in trace["spans"]] == [
        REQUEST,
        "chat.turn",
        "rag.rerank",
        "rag.answer",
        "llm.complete",
    ]
    call = by_name["llm.complete"]
    assert call["parent_span_id"] == ids["answer"]
    assert (call["offset_ms"], call["duration_ms"]) == (210.0, 600.0)
    assert (call["input_tokens"], call["output_tokens"], call["cost_usd"]) == (1200, 80, 0.25)
    assert (call["failure_code"], call["failures"]) == ("provider_error", ["PROVIDER_ERROR"])
    assert call["events"] == [{"name": "llm.target_failed", "offset_ms": 5.0, "attributes": {}}]
    turn = by_name["chat.turn"]
    assert (turn["failure_code"], turn["failures"]) == ("provider_error", [])  # not the origin
    assert (turn["input_tokens"], turn["cost_usd"]) == (None, None)


async def test_pages_follow_the_cursor_without_gaps_or_repeats(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store
) -> None:
    for n in range(5):
        await store.span(
            world.tenant_a, trace_id(n), "GET /v1/collections", at=T0 + timedelta(seconds=n // 2)
        )  # pairs share a start time
    seen, cursor = [], None
    for _ in range(5):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await client.get("/v1/traces", params=params, headers=auth(jwks))).json()
        seen += [item["trace_id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [trace_id(n) for n in (4, 3, 2, 1, 0)]


async def test_a_malformed_cursor_is_a_bad_request(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    for cursor in ("not-a-cursor", "WyIyMDI2LTEyLTI3VDEyOjAwOjAwIiwgInh5eiJd"):
        response = await client.get("/v1/traces", params={"cursor": cursor}, headers=auth(jwks))
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid cursor"


async def test_filters_by_purpose_time_and_failure(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store
) -> None:
    await store.turn(world.tenant_a, trace_id(1), at=T0)
    await store.turn(world.tenant_a, trace_id(2), at=T0 + timedelta(hours=1), provider_error=True)
    await store.span(
        world.tenant_a,
        trace_id(3),
        "POST /v1/documents/{document_id}/complete",
        at=T0 + timedelta(hours=2),
    )

    async def listed(**params: str) -> list[str]:
        response = await client.get("/v1/traces", params=params, headers=auth(jwks))
        assert response.status_code == 200, response.text
        return [item["trace_id"] for item in response.json()["items"]]

    assert await listed() == [trace_id(3), trace_id(2), trace_id(1)]
    assert await listed(purpose="rag.answer") == [trace_id(2), trace_id(1)]
    assert await listed(purpose="rag.rewrite") == []
    assert await listed(failure="PROVIDER_ERROR") == [trace_id(2)]
    assert await listed(failure="RETRIEVAL_MISS") == []
    window = {"since": "2026-12-27T12:30:00Z", "until": "2026-12-27T14:00:00Z"}
    assert await listed(**window) == [trace_id(2)]
    bad = await client.get("/v1/traces", params={"failure": "NOPE"}, headers=auth(jwks))
    assert bad.status_code == 422


async def test_a_failure_search_stops_after_its_budget_and_goes_on_from_the_cursor(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "BATCH", 2)
    monkeypatch.setattr(service, "SCAN", 4)
    await store.turn(world.tenant_a, trace_id(1), at=T0, provider_error=True)  # the oldest
    for n in range(2, 8):
        await store.span(
            world.tenant_a, trace_id(n), "GET /v1/collections", at=T0 + timedelta(minutes=n)
        )
    params: dict[str, Any] = {"failure": "PROVIDER_ERROR"}
    first = (await client.get("/v1/traces", params=params, headers=auth(jwks))).json()
    assert first["items"] == []
    assert first["next_cursor"] is not None
    params["cursor"] = first["next_cursor"]
    second = (await client.get("/v1/traces", params=params, headers=auth(jwks))).json()
    assert [item["trace_id"] for item in second["items"]] == [trace_id(1)]
    assert second["next_cursor"] is None


async def test_a_not_helpful_answer_is_a_wrong_answer(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    ids = await store.turn(world.tenant_a, trace_id(1))
    await store.turn(world.tenant_a, trace_id(2), at=T0 + timedelta(minutes=1))
    thread, answer = new_id(), new_id()
    await admin.execute(
        "INSERT INTO threads (id, tenant_id, user_id) VALUES ($1, $2, $3)",
        thread,
        world.tenant_a,
        world.adam,
    )
    for trace, rating in ((trace_id(1), "down"), (trace_id(2), "up")):
        message = answer if rating == "down" else new_id()
        await admin.execute(
            "INSERT INTO messages (id, tenant_id, thread_id, role, content, trace_id) "
            "VALUES ($1, $2, $3, 'assistant', 'An answer.', $4)",
            message,
            world.tenant_a,
            thread,
            trace,
        )
        await admin.execute(
            "INSERT INTO feedback (tenant_id, message_id, user_id, rating) VALUES ($1, $2, $3, $4)",
            world.tenant_a,
            message,
            world.adam,
            rating,
        )
    page = (await client.get("/v1/traces", headers=auth(jwks))).json()
    failures = {item["trace_id"]: item["failures"] for item in page["items"]}
    assert failures == {
        trace_id(1): [{"code": "WRONG_ANSWER", "span_id": ids["turn"]}],
        trace_id(2): [],
    }


async def test_todays_threshold_marks_an_old_trace(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await store.turn(world.tenant_a, trace_id(1), top_score=-1.5)  # answered then
    url = f"/v1/traces/{trace_id(1)}"
    assert (await client.get(url, headers=auth(jwks))).json()["failures"] == []
    monkeypatch.setattr(app.state.resources.settings, "rag_abstain_threshold", 0.0)
    assert (await client.get(url, headers=auth(jwks))).json()["failures"] == [
        {"code": "RETRIEVAL_MISS", "span_id": ids["rerank"]}
    ]


async def test_another_tenants_trace_is_not_found_and_not_listed(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store
) -> None:
    await store.turn(world.tenant_b, trace_id(9))
    response = await client.get(f"/v1/traces/{trace_id(9)}", headers=auth(jwks))
    assert response.status_code == 404
    assert (await client.get("/v1/traces", headers=auth(jwks))).json()["items"] == []
    mine = await client.get(f"/v1/traces/{trace_id(9)}", headers=auth(jwks, "sub-bob", "tenant-b"))
    assert mine.status_code == 200
    unknown = await client.get(f"/v1/traces/{trace_id(8)}", headers=auth(jwks))
    assert unknown.status_code == 404


@pytest.mark.parametrize("path", ["/v1/traces", f"/v1/traces/{trace_id(1)}"])
async def test_a_member_may_not_read_traces(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, store: Store, path: str
) -> None:
    await store.turn(world.tenant_a, trace_id(1))
    response = await client.get(path, headers=auth(jwks, "sub-adam"))
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


async def test_a_malformed_trace_id_is_rejected(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    for bad in ("ABC", "g" * 32, "a" * 33):
        assert (await client.get(f"/v1/traces/{bad}", headers=auth(jwks))).status_code == 422


async def test_a_stored_trace_reads_back_and_reading_makes_no_trace(
    app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    tenant = {tracing.TENANT_ID: str(world.tenant_a)}
    with spans.span("chat.turn", tenant) as turn, spans.span("rag.answer"):
        pass
    writer = app.state.resources.trace_writer
    await writer.flush()
    stored = format(turn.get_span_context().trace_id, "032x")
    response = await client.get(f"/v1/traces/{stored}", headers=auth(jwks))
    assert response.status_code == 200
    assert [s["name"] for s in response.json()["spans"]] == ["chat.turn", "rag.answer"]
    assert (await client.get("/v1/traces", headers=auth(jwks))).status_code == 200
    await writer.flush()
    assert await admin.fetchval("SELECT count(DISTINCT trace_id) FROM spans") == 1


async def test_a_trace_with_too_many_spans_is_cut_and_says_so(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "MAX_SPANS", 3)
    root = await store.span(world.tenant_a, trace_id(1), "job.run", duration_ms=100)
    for n in range(4):
        await store.span(world.tenant_a, trace_id(1), "llm.embed", parent=root, start_ms=n + 1)
    trace = (await client.get(f"/v1/traces/{trace_id(1)}", headers=auth(jwks))).json()
    assert (trace["truncated"], trace["span_count"], len(trace["spans"])) == (True, 3, 3)
