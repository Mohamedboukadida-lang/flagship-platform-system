"""The `llm_calls` ledger: one row per model call, the record of truth for spend (spec 9).

Rows carry ids, counts, the model and the price, never prompt or answer text.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core.db import tenant_session_for
from lotse.core.ids import new_id
from lotse.settings import Tier


@dataclass(frozen=True)
class LedgerEntry:
    tenant_id: UUID
    user_id: UUID | None  # None for background jobs
    purpose: str
    tier: Tier
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    latency_ms: int
    prompt_hash: str | None
    trace_id: str | None


class Ledger(Protocol):
    async def record(self, entry: LedgerEntry) -> None: ...


_INSERT = text(
    """
    INSERT INTO llm_calls (id, tenant_id, user_id, purpose, tier, model, input_tokens,
                           output_tokens, cost_usd, latency_ms, prompt_hash, trace_id)
    VALUES (:id, :tenant_id, :user_id, :purpose, :tier, :model, :input_tokens,
            :output_tokens, :cost_usd, :latency_ms, :prompt_hash, :trace_id)
    """
)


class SqlLedger:
    """Writes each row in its own short transaction, apart from the caller's: a call that was
    paid for stays on record even if the caller's work then fails and rolls back."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def record(self, entry: LedgerEntry) -> None:
        async with tenant_session_for(self._sessions, entry.tenant_id, entry.user_id) as session:
            await session.execute(
                _INSERT,
                {
                    "id": new_id(),
                    "tenant_id": entry.tenant_id,
                    "user_id": entry.user_id,
                    "purpose": entry.purpose,
                    "tier": entry.tier,
                    "model": entry.model,
                    "input_tokens": entry.input_tokens,
                    "output_tokens": entry.output_tokens,
                    "cost_usd": entry.cost_usd,
                    "latency_ms": entry.latency_ms,
                    "prompt_hash": entry.prompt_hash,
                    "trace_id": entry.trace_id,
                },
            )
