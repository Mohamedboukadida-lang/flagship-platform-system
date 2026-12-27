"""The gateway against Postgres: each answered call leaves one llm_calls row (M2 slice 3)."""

from decimal import Decimal

import asyncpg
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.llm.client import Message, TransientProviderError
from lotse.llm.fake import FakeChatClient
from lotse.llm.gateway import CallContext, Gateway, LLMRequest
from lotse.llm.ledger import SqlLedger
from lotse.llm.tiers import TierConfig
from lotse.settings import TIERS, LLMTarget

from ..conftest import World

PRICED = LLMTarget(
    provider="ollama",
    model="qwen2.5:7b",
    input_usd_per_mtok=Decimal("0.15"),
    output_usd_per_mtok=Decimal("0.60"),
)
FALLBACK = LLMTarget(provider="spare", model="llama3.1:8b")
HASH = "0f" * 32


async def no_sleep(seconds: float) -> None:
    return None


def gateway(sessions: async_sessionmaker[AsyncSession], **clients: FakeChatClient) -> Gateway:
    tiers = TierConfig({tier: [PRICED, FALLBACK] for tier in TIERS})
    return Gateway(clients, tiers, SqlLedger(sessions), sleep=no_sleep)


def request() -> LLMRequest:
    return LLMRequest(
        purpose="rag.answer",
        messages=(Message(role="user", content="How many days of leave per year?"),),
        prompt_hash=HASH,
    )


async def rows(admin: asyncpg.Connection) -> list[asyncpg.Record]:
    return await admin.fetch("SELECT * FROM llm_calls ORDER BY id")


async def test_a_call_writes_one_row_with_tokens_and_cost(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, world: World
) -> None:
    chat = FakeChatClient(replies=["Fourteen days."])
    spare = FakeChatClient()
    ctx = CallContext(tenant_id=world.tenant_a, user_id=world.alice)

    with TracerProvider().get_tracer("test").start_as_current_span("chat") as span:
        await gateway(sessions, ollama=chat, spare=spare).complete(ctx, request())
    trace_id = format(span.get_span_context().trace_id, "032x")

    [row] = await rows(admin)
    assert (row["tenant_id"], row["user_id"]) == (world.tenant_a, world.alice)
    assert (row["purpose"], row["tier"], row["model"]) == ("rag.answer", "strong", "qwen2.5:7b")
    assert (row["input_tokens"], row["output_tokens"]) == (7, 2)
    assert row["cost_usd"] == Decimal("0.000002")  # (7 * 0.15 + 2 * 0.60) / 1e6 = 2.25e-6
    assert row["cache_tier"] is None
    assert row["prompt_hash"] == HASH
    assert row["trace_id"] == trace_id
    assert row["latency_ms"] >= 0


async def test_a_job_call_has_no_user_and_the_row_names_the_fallback(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
    exported_spans: InMemorySpanExporter,
) -> None:
    chat = FakeChatClient(replies=[TransientProviderError("down")] * 3)
    spare = FakeChatClient(replies=["Fourteen days."])
    ctx = CallContext(tenant_id=world.tenant_b, user_id=None)

    await gateway(sessions, ollama=chat, spare=spare).complete(ctx, request())

    [row] = await rows(admin)
    assert (row["tenant_id"], row["user_id"]) == (world.tenant_b, None)
    assert row["model"] == "llama3.1:8b"
    assert row["cost_usd"] == Decimal(0)
    # Outside a request the call's own span starts the trace.
    [call_span] = [s for s in exported_spans.get_finished_spans() if s.name == "llm.complete"]
    assert row["trace_id"] == format(call_span.context.trace_id, "032x")


async def test_failed_calls_write_no_row(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, world: World
) -> None:
    def down() -> FakeChatClient:
        return FakeChatClient(replies=[TransientProviderError("down")] * 3)

    gw = gateway(sessions, ollama=down(), spare=down())
    ctx = CallContext(tenant_id=world.tenant_a, user_id=world.alice)
    with pytest.raises(TransientProviderError):
        await gw.complete(ctx, request())
    assert await rows(admin) == []
