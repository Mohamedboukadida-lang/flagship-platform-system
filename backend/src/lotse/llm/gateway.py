"""Every chat completion in the platform goes through `Gateway.complete` (spec section 9).

This slice does: tier to model chain, bounded retries with backoff and `Retry-After`, a
circuit breaker per provider, fallback along the tier's chain, and one `llm_calls` row per
answered call. Budget, cache and the router arrive in M7 and slot in before the call.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any
from uuid import UUID

from opentelemetry.trace import Span
from pydantic import BaseModel, ConfigDict, Field

from lotse.core import errors, spans, tracing
from lotse.core.tracing import current_trace_id
from lotse.llm.breaker import CircuitBreaker
from lotse.llm.client import (
    ChatClient,
    Completion,
    Message,
    ProviderError,
    TransientProviderError,
)
from lotse.llm.ledger import Ledger, LedgerEntry
from lotse.llm.retry import retry_transient
from lotse.llm.tiers import TierConfig, cost_usd
from lotse.settings import Tier

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CallContext:
    """Who the call is for: the ledger row and, later, the budget belong to this tenant."""

    tenant_id: UUID
    user_id: UUID | None  # None for background jobs


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    # What the call is for, dotted, e.g. "rag.answer". Spend is reported per purpose.
    purpose: str = Field(pattern=r"^[a-z_]+(\.[a-z_]+)*$", max_length=64)
    tier: Tier = "strong"
    messages: tuple[Message, ...] = Field(min_length=1)
    # sha256 of the prompt template and version (slice 4), so the ledger can tell prompts apart.
    prompt_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    max_output_tokens: int = Field(default=1024, ge=1, le=32_768)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    json_schema: dict[str, Any] | None = None


class Gateway:
    def __init__(
        self,
        clients: Mapping[str, ChatClient],
        tiers: TierConfig,
        ledger: Ledger,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        missing = sorted(tiers.providers() - clients.keys())
        if missing:
            raise ValueError(f"no client for provider: {', '.join(missing)}")
        self._clients, self._tiers, self._ledger = clients, tiers, ledger
        self._clock, self._sleep = clock, sleep
        self._breakers = {name: CircuitBreaker(clock=clock) for name in clients}

    def breaker(self, provider: str) -> CircuitBreaker:
        return self._breakers[provider]

    async def complete(self, ctx: CallContext, req: LLMRequest) -> Completion:
        """The first answer along the tier's chain. A target whose breaker is open is
        skipped; one that still fails transiently after its retries hands over to the next.
        Any other error (a rejected request, a malformed answer) is raised at once: another
        model would not fix the request.

        Raises TransientProviderError when no target answered; the caller may try later.
        One `llm.complete` span covers the call, its retries and fallbacks.
        """
        attributes = {
            tracing.TENANT_ID: str(ctx.tenant_id),
            tracing.PURPOSE: req.purpose,
            tracing.ROUTE_TIER: req.tier,
            tracing.PROMPT_HASH: req.prompt_hash,
            tracing.GEN_AI_OPERATION: "chat",
        }
        with spans.span("llm.complete", attributes) as call_span:
            try:
                return await self._complete(ctx, req, call_span)
            except ProviderError:
                spans.fail(call_span, errors.ProviderError.code)
                raise

    async def _complete(self, ctx: CallContext, req: LLMRequest, call_span: Span) -> Completion:
        fields = {"tenant_id": str(ctx.tenant_id), "purpose": req.purpose, "tier": req.tier}
        last_error: TransientProviderError | None = None
        for target in self._tiers.chain(req.tier):
            target_fields = {**fields, "provider": target.provider, "model": target.model}
            breaker = self._breakers[target.provider]
            target_event = {
                tracing.GEN_AI_PROVIDER: target.provider,
                tracing.GEN_AI_REQUEST_MODEL: target.model,
            }
            if not breaker.allow():
                call_span.add_event("llm.target_skipped", target_event)
                log.warning("llm target skipped, circuit open", extra=target_fields)
                continue
            call = partial(
                self._clients[target.provider].complete,
                target.model,
                req.messages,
                max_output_tokens=req.max_output_tokens,
                temperature=req.temperature,
                json_schema=req.json_schema,
            )
            started = self._clock()
            try:
                completion = await retry_transient(call, sleep=self._sleep)
            except TransientProviderError as exc:
                breaker.failure()
                last_error = exc
                call_span.add_event(
                    "llm.target_failed", {**target_event, "error.type": type(exc).__name__}
                )
                log.warning("llm target failed", extra={**target_fields, "error": str(exc)})
                continue
            except BaseException:
                breaker.release()
                raise
            breaker.success()

            latency_ms = round((self._clock() - started) * 1000)
            cost = cost_usd(target, completion.usage)
            call_span.set_attributes(
                {
                    **target_event,
                    tracing.GEN_AI_INPUT_TOKENS: completion.usage.input_tokens,
                    tracing.GEN_AI_OUTPUT_TOKENS: completion.usage.output_tokens,
                    tracing.COST_USD: float(cost),
                }
            )
            await self._ledger.record(
                LedgerEntry(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    purpose=req.purpose,
                    tier=req.tier,
                    model=target.model,
                    input_tokens=completion.usage.input_tokens,
                    output_tokens=completion.usage.output_tokens,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    prompt_hash=req.prompt_hash,
                    trace_id=current_trace_id(),
                )
            )
            log.info(
                "llm call",
                extra={
                    **target_fields,
                    "input_tokens": completion.usage.input_tokens,
                    "output_tokens": completion.usage.output_tokens,
                    "cost_usd": str(cost),
                    "latency_ms": latency_ms,
                    "finish_reason": completion.finish_reason,
                },
            )
            return completion
        raise TransientProviderError(f"no model of tier {req.tier} answered") from last_error
