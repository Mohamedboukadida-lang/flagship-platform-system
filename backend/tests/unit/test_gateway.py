"""The gateway's rules, one by one: tiers and prices, retries, the breaker, fallback, ledger."""

import asyncio
import logging
from decimal import Decimal

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import ValidationError

from lotse.core import tracing
from lotse.core.ids import new_id
from lotse.llm.breaker import CircuitBreaker
from lotse.llm.client import (
    ChatClient,
    Completion,
    Message,
    ProviderError,
    TransientProviderError,
    Usage,
)
from lotse.llm.fake import FakeChatClient, FakeLedger
from lotse.llm.gateway import CallContext, Gateway, LLMRequest
from lotse.llm.retry import retry_transient
from lotse.llm.tiers import TierConfig, cost_usd
from lotse.settings import DEFAULT_TIERS, TIERS, LLMProvider, LLMTarget, Settings


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sleeps:
    """Records waits instead of waiting; advances the clock so latency adds up."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.waits: list[float] = []
        self._clock = clock

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        if self._clock is not None:
            self._clock.now += seconds


def transient(retry_after: float | None = None) -> TransientProviderError:
    return TransientProviderError("chat call answered 503", retry_after=retry_after)


def no_jitter(low: float, high: float) -> float:
    return 1.0


# Tiers and prices


def target(provider: str = "ollama", model: str = "m", inp: str = "0", out: str = "0"):
    return LLMTarget(
        provider=provider,
        model=model,
        input_usd_per_mtok=Decimal(inp),
        output_usd_per_mtok=Decimal(out),
    )


def make_settings(**overrides: object) -> Settings:
    required = {
        "s3_bucket": "lotse-test",
        "database_url": "postgresql+asyncpg://app@db.test/lotse",
        "platform_database_url": "postgresql://platform@db.test/lotse",
        "redis_url": "redis://redis.test/0",
        "oidc_issuer": "http://issuer.test/realms/lotse",
        "oidc_jwks_url": "http://issuer.test/jwks",
    }
    return Settings.model_validate({**required, **overrides})


def tiers(**chains: list[LLMTarget]) -> TierConfig:
    return TierConfig({**DEFAULT_TIERS, **chains})


def test_default_tiers_are_all_ollama_and_the_judge_is_another_family() -> None:
    config = TierConfig.from_settings(make_settings())
    assert config.providers() == {"ollama"}
    assert config.chain("strong")[0].model == "qwen2.5:7b"
    assert config.chain("judge")[0].model.split(":")[0] != "qwen2.5"


def test_tier_config_needs_every_tier() -> None:
    with pytest.raises(ValueError, match="judge"):
        TierConfig({k: v for k, v in DEFAULT_TIERS.items() if k != "judge"})
    with pytest.raises(ValueError, match="cheap"):
        TierConfig({**DEFAULT_TIERS, "cheap": []})


def test_chain_keeps_the_configured_order() -> None:
    config = tiers(strong=[target(model="first"), target("hosted", "second")])
    assert [t.model for t in config.chain("strong")] == ["first", "second"]
    assert config.providers() == {"ollama", "hosted"}


def test_settings_reject_a_target_on_an_unknown_provider() -> None:
    with pytest.raises(ValidationError, match="unknown provider 'hosted'"):
        make_settings(llm_tiers={**DEFAULT_TIERS, "strong": [target("hosted")]})


def test_settings_reject_a_missing_tier() -> None:
    partial = {k: v for k, v in DEFAULT_TIERS.items() if k != "local"}
    with pytest.raises(ValidationError, match="'local' has no model"):
        make_settings(llm_tiers=partial)


def test_settings_reject_a_tier_with_an_empty_list() -> None:
    with pytest.raises(ValidationError, match="'cheap' has no model"):
        make_settings(llm_tiers={**DEFAULT_TIERS, "cheap": []})


def test_settings_reject_a_rerank_keep_above_candidates() -> None:
    with pytest.raises(ValidationError, match="rag_rerank_keep"):
        make_settings(rag_rerank_keep=8, rag_rerank_candidates=6)


def test_settings_accept_a_second_provider() -> None:
    settings = make_settings(
        llm_providers={
            "ollama": LLMProvider(base_url="http://localhost:11434/v1"),
            "hosted": LLMProvider(base_url="https://models.example.test/v1"),
        },
        llm_tiers={**DEFAULT_TIERS, "strong": [target(), target("hosted")]},
    )
    assert [t.provider for t in settings.llm_tiers["strong"]] == ["ollama", "hosted"]


def test_cost_uses_both_prices_per_million_tokens() -> None:
    priced = target(inp="0.15", out="0.60")
    assert cost_usd(priced, Usage(input_tokens=1_000_000, output_tokens=0)) == Decimal("0.15")
    assert cost_usd(priced, Usage(input_tokens=0, output_tokens=1_000_000)) == Decimal("0.60")
    assert cost_usd(priced, Usage(input_tokens=2000, output_tokens=500)) == Decimal("0.000600")


def test_cost_rounds_half_up_to_a_millionth() -> None:
    priced = target(inp="0.5")  # 0.0000005 per token
    assert cost_usd(priced, Usage(input_tokens=1, output_tokens=0)) == Decimal("0.000001")
    assert cost_usd(priced, Usage(input_tokens=3, output_tokens=0)) == Decimal("0.000002")


def test_local_models_cost_nothing() -> None:
    assert cost_usd(target(), Usage(input_tokens=10**6, output_tokens=10**6)) == Decimal(0)


# Retries


async def test_retry_returns_the_first_answer() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        return "ok"

    assert await retry_transient(call, sleep=Sleeps()) == "ok"
    assert len(calls) == 1


async def test_retry_backs_off_exponentially_up_to_the_cap() -> None:
    errors = [transient(), transient(), transient(), transient()]

    async def call() -> str:
        if errors:
            raise errors.pop(0)
        return "ok"

    sleeps = Sleeps()
    result = await retry_transient(
        call, attempts=5, base_delay=1.5, max_delay=4.0, sleep=sleeps, jitter=no_jitter
    )
    assert result == "ok"
    assert sleeps.waits == [1.5, 3.0, 4.0, 4.0]


async def test_retry_jitter_scales_the_wait() -> None:
    errors = [transient()]

    async def call() -> str:
        if errors:
            raise errors.pop(0)
        return "ok"

    bounds: list[tuple[float, float]] = []

    def jitter(low: float, high: float) -> float:
        bounds.append((low, high))
        return 1.2

    sleeps = Sleeps()
    await retry_transient(call, base_delay=0.5, sleep=sleeps, jitter=jitter)
    assert bounds == [(0.8, 1.2)]
    assert sleeps.waits == [pytest.approx(0.6)]


async def test_retry_gives_up_after_the_last_attempt() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        raise transient()

    sleeps = Sleeps()
    with pytest.raises(TransientProviderError):
        await retry_transient(call, attempts=3, sleep=sleeps, jitter=no_jitter)
    assert len(calls) == 3
    assert len(sleeps.waits) == 2


async def test_retry_waits_what_retry_after_asks() -> None:
    errors = [transient(retry_after=2.5)]

    async def call() -> str:
        if errors:
            raise errors.pop(0)
        return "ok"

    sleeps = Sleeps()
    await retry_transient(call, max_delay=4.0, sleep=sleeps, jitter=no_jitter)
    assert sleeps.waits == [2.5]


async def test_retry_after_at_the_cap_is_waited() -> None:
    errors = [transient(retry_after=4.0)]

    async def call() -> str:
        if errors:
            raise errors.pop(0)
        return "ok"

    sleeps = Sleeps()
    await retry_transient(call, max_delay=4.0, sleep=sleeps)
    assert sleeps.waits == [4.0]


async def test_retry_after_beyond_the_cap_is_raised_at_once() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        raise transient(retry_after=60)

    sleeps = Sleeps()
    with pytest.raises(TransientProviderError):
        await retry_transient(call, max_delay=4.0, sleep=sleeps)
    assert len(calls) == 1
    assert sleeps.waits == []


async def test_retry_does_not_retry_permanent_errors() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        raise ProviderError("chat call answered 400")

    with pytest.raises(ProviderError):
        await retry_transient(call, sleep=Sleeps())
    assert len(calls) == 1


async def test_retry_needs_one_attempt() -> None:
    async def call() -> str:
        return "ok"

    with pytest.raises(ValueError, match="attempts"):
        await retry_transient(call, attempts=0)


# Circuit breaker


def test_breaker_opens_after_threshold_consecutive_failures() -> None:
    breaker = CircuitBreaker(threshold=3, cooldown_seconds=30, clock=Clock())
    breaker.failure()
    breaker.failure()
    assert breaker.allow()
    breaker.failure()
    assert breaker.state == "open"
    assert not breaker.allow()


def test_breaker_success_resets_the_count() -> None:
    breaker = CircuitBreaker(threshold=3, clock=Clock())
    breaker.failure()
    breaker.failure()
    breaker.success()
    breaker.failure()
    breaker.failure()
    assert breaker.state == "closed"


def test_breaker_half_open_lets_exactly_one_trial_through() -> None:
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=30, clock=clock)
    breaker.failure()
    clock.now += 29.9
    assert not breaker.allow()
    clock.now += 0.1
    assert breaker.state == "half_open"
    assert breaker.allow()
    assert not breaker.allow()  # the trial is still out


def test_breaker_closes_when_the_trial_succeeds() -> None:
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=30, clock=clock)
    breaker.failure()
    clock.now += 30
    assert breaker.allow()
    breaker.success()
    assert breaker.state == "closed"
    assert breaker.allow()
    assert breaker.allow()


def test_breaker_reopens_for_a_full_cooldown_when_the_trial_fails() -> None:
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=30, clock=clock)
    breaker.failure()
    clock.now += 30
    assert breaker.allow()
    breaker.failure()
    assert breaker.state == "open"
    clock.now += 29
    assert not breaker.allow()
    clock.now += 1
    assert breaker.allow()


def test_breaker_release_frees_the_trial_without_counting() -> None:
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=30, clock=clock)
    breaker.failure()
    clock.now += 30
    assert breaker.allow()
    breaker.release()
    assert breaker.state == "half_open"
    assert breaker.allow()


def test_breaker_rejects_nonsense_settings() -> None:
    with pytest.raises(ValueError, match="threshold"):
        CircuitBreaker(threshold=0)
    with pytest.raises(ValueError, match="cooldown"):
        CircuitBreaker(cooldown_seconds=0)


# The gateway


TENANT, USER = new_id(), new_id()
CTX = CallContext(tenant_id=TENANT, user_id=USER)
HASH = "ab" * 32


def request(**overrides: object) -> LLMRequest:
    values: dict[str, object] = {
        "purpose": "rag.answer",
        "messages": (Message(role="user", content="How many leave days?"),),
    }
    values.update(overrides)
    return LLMRequest.model_validate(values)


class Rig:
    """A gateway over fake clients: `local` and `hosted`, both for the strong tier."""

    def __init__(self, local: ChatClient, hosted: ChatClient | None = None) -> None:
        self.clock = Clock()
        self.sleeps = Sleeps(self.clock)
        self.ledger = FakeLedger()
        strong = [target("local", "small", "0.1", "0.2")]
        clients = {"local": local}
        if hosted is not None:
            strong.append(target("hosted", "big", "1", "2"))
            clients["hosted"] = hosted
        config = TierConfig({**{t: [target("local", "small")] for t in TIERS}, "strong": strong})
        self.gateway = Gateway(clients, config, self.ledger, clock=self.clock, sleep=self.sleeps)


async def test_gateway_calls_the_tier_model_with_the_request() -> None:
    local = FakeChatClient(replies=["fourteen days"])
    rig = Rig(local)
    schema = {"type": "object"}
    completion = await rig.gateway.complete(
        CTX, request(max_output_tokens=64, temperature=0.3, json_schema=schema)
    )
    assert completion.text == "fourteen days"
    [call] = local.calls
    assert call.model == "small"
    assert call.messages == (Message(role="user", content="How many leave days?"),)
    assert (call.max_output_tokens, call.temperature, call.json_schema) == (64, 0.3, schema)


async def test_gateway_uses_the_requested_tier() -> None:
    local = FakeChatClient(replies=["ok"])
    rig = Rig(local)
    await rig.gateway.complete(CTX, request(tier="cheap"))
    assert rig.ledger.entries[0].tier == "cheap"
    assert local.calls[0].model == "small"


async def test_gateway_writes_one_ledger_row_with_tokens_and_cost(
    exported_spans: InMemorySpanExporter,
) -> None:
    rig = Rig(FakeChatClient(replies=["fourteen days of leave"]))
    await rig.gateway.complete(CTX, request(prompt_hash=HASH))
    [entry] = rig.ledger.entries
    assert (entry.tenant_id, entry.user_id) == (TENANT, USER)
    assert (entry.purpose, entry.tier, entry.model) == ("rag.answer", "strong", "small")
    assert (entry.input_tokens, entry.output_tokens) == (4, 4)
    assert entry.cost_usd == Decimal("0.000001")  # (4*0.1 + 4*0.2) / 1e6 = 1.2e-6
    assert entry.prompt_hash == HASH
    assert entry.latency_ms == 0
    [call_span] = exported_spans.get_finished_spans()  # the call's own span
    assert call_span.name == "llm.complete"
    assert entry.trace_id == format(call_span.context.trace_id, "032x")


async def test_gateway_latency_covers_retries() -> None:
    rig = Rig(FakeChatClient(replies=[transient(retry_after=1.5), "ok"]))
    await rig.gateway.complete(CTX, request())
    assert rig.ledger.entries[0].latency_ms == 1500


async def test_gateway_retries_transient_errors_on_the_same_target() -> None:
    local = FakeChatClient(replies=[transient(), "ok"])
    hosted = FakeChatClient(replies=["unused"])
    rig = Rig(local, hosted)
    assert (await rig.gateway.complete(CTX, request())).text == "ok"
    assert len(local.calls) == 2
    assert hosted.calls == []
    assert rig.gateway.breaker("local").state == "closed"


async def test_gateway_falls_back_when_a_target_stays_down() -> None:
    local = FakeChatClient(replies=[transient(), transient(), transient()])
    hosted = FakeChatClient(replies=["from the fallback"])
    rig = Rig(local, hosted)
    completion = await rig.gateway.complete(CTX, request())
    assert completion.text == "from the fallback"
    assert len(local.calls) == 3
    [entry] = rig.ledger.entries
    assert entry.model == "big"
    assert entry.tier == "strong"


async def test_gateway_falls_back_at_once_on_a_long_retry_after() -> None:
    local = FakeChatClient(replies=[transient(retry_after=120)])
    hosted = FakeChatClient(replies=["ok"])
    rig = Rig(local, hosted)
    await rig.gateway.complete(CTX, request())
    assert len(local.calls) == 1
    assert rig.sleeps.waits == []


async def test_gateway_raises_transient_when_every_target_failed() -> None:
    rig = Rig(FakeChatClient(replies=[transient()] * 3), FakeChatClient(replies=[transient()] * 3))
    with pytest.raises(TransientProviderError, match="no model of tier strong") as caught:
        await rig.gateway.complete(CTX, request())
    assert isinstance(caught.value.__cause__, TransientProviderError)
    assert rig.ledger.entries == []


async def test_gateway_does_not_fall_back_on_a_permanent_error() -> None:
    hosted = FakeChatClient(replies=["unused"])
    rig = Rig(FakeChatClient(replies=[ProviderError("chat call answered 400")]), hosted)
    with pytest.raises(ProviderError, match="400"):
        await rig.gateway.complete(CTX, request())
    assert hosted.calls == []
    assert rig.ledger.entries == []
    assert rig.gateway.breaker("local").state == "closed"


async def test_gateway_opens_the_breaker_and_skips_the_provider() -> None:
    # Five requests, three attempts each, then answers.
    local = FakeChatClient(replies=[transient()] * 15, default=lambda messages: "local")
    hosted = FakeChatClient(default=lambda messages: "hosted")
    rig = Rig(local, hosted)
    for _ in range(5):
        assert (await rig.gateway.complete(CTX, request())).text == "hosted"
    assert rig.gateway.breaker("local").state == "open"
    assert len(local.calls) == 15

    assert (await rig.gateway.complete(CTX, request())).text == "hosted"
    assert len(local.calls) == 15  # skipped while open

    # Past the cooldown: one trial, which succeeds. Not exactly 30 s: the retry waits moved
    # the clock by jittered amounts, and opened_at + 30 - opened_at can come out below 30.
    # The exact boundary is tested on the breaker alone, with round numbers.
    rig.clock.now += 31
    assert (await rig.gateway.complete(CTX, request())).text == "local"
    assert rig.gateway.breaker("local").state == "closed"


async def test_gateway_raises_when_every_breaker_is_open() -> None:
    local = FakeChatClient(replies=[transient()] * 15)
    rig = Rig(local)
    for _ in range(5):
        with pytest.raises(TransientProviderError):
            await rig.gateway.complete(CTX, request())
    with pytest.raises(TransientProviderError, match="no model") as caught:
        await rig.gateway.complete(CTX, request())
    assert caught.value.__cause__ is None
    assert len(local.calls) == 15


async def test_gateway_frees_the_trial_on_cancellation() -> None:
    started = asyncio.Event()

    class Hanging:
        async def complete(self, *args: object, **kwargs: object) -> Completion:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("never answers")

    rig = Rig(Hanging())
    breaker = rig.gateway.breaker("local")
    for _ in range(5):
        breaker.failure()
    rig.clock.now += 30
    task = asyncio.create_task(rig.gateway.complete(CTX, request()))
    async with asyncio.timeout(5):  # a skipped trial would never start
        await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert breaker.allow()  # the trial slot is free again


async def test_gateway_needs_a_client_for_every_provider() -> None:
    config = TierConfig({**DEFAULT_TIERS, "strong": [target("hosted")]})
    with pytest.raises(ValueError, match="hosted"):
        Gateway({"ollama": FakeChatClient()}, config, FakeLedger())


async def test_gateway_logs_ids_and_counts_not_content(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(
        FakeChatClient(replies=[transient(), transient(), transient()]),
        FakeChatClient(replies=["secret answer"]),
    )
    with caplog.at_level(logging.INFO, logger="lotse.llm.gateway"):
        await rig.gateway.complete(
            CTX, request(messages=(Message(role="user", content="secret question"),))
        )
    assert [r.getMessage() for r in caplog.records] == ["llm target failed", "llm call"]
    for record in caplog.records:
        assert "secret" not in str(record.__dict__)
    assert caplog.records[-1].__dict__["output_tokens"] == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("purpose", "Rag.Answer"),
        ("purpose", "rag..answer"),
        ("purpose", "a" * 65),
        ("tier", "embed"),
        ("messages", ()),
        ("prompt_hash", "AB" * 32),
        ("max_output_tokens", 0),
        ("temperature", 2.5),
    ],
)
def test_request_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        request(**{field: value})


# The call's span


def one_span(exported: InMemorySpanExporter) -> ReadableSpan:
    [done] = [s for s in exported.get_finished_spans() if s.name == "llm.complete"]
    return done


async def test_a_call_span_names_the_model_tokens_and_cost(
    exported_spans: InMemorySpanExporter,
) -> None:
    rig = Rig(FakeChatClient(replies=["fourteen days of leave"]))
    await rig.gateway.complete(CTX, request(prompt_hash=HASH))
    done = one_span(exported_spans)
    assert dict(done.attributes or {}) == {
        tracing.TENANT_ID: str(TENANT),
        tracing.PURPOSE: "rag.answer",
        tracing.ROUTE_TIER: "strong",
        tracing.PROMPT_HASH: HASH,
        tracing.GEN_AI_OPERATION: "chat",
        tracing.GEN_AI_PROVIDER: "local",
        tracing.GEN_AI_REQUEST_MODEL: "small",
        tracing.GEN_AI_INPUT_TOKENS: 4,
        tracing.GEN_AI_OUTPUT_TOKENS: 4,
        tracing.COST_USD: 0.000001,
    }
    assert done.events == ()


async def test_a_fallback_is_an_event_on_the_call_span(
    exported_spans: InMemorySpanExporter,
) -> None:
    rig = Rig(FakeChatClient(replies=[transient()] * 3), FakeChatClient(replies=["ok"]))
    await rig.gateway.complete(CTX, request())
    done = one_span(exported_spans)
    assert [(e.name, dict(e.attributes or {})) for e in done.events] == [
        (
            "llm.target_failed",
            {
                tracing.GEN_AI_PROVIDER: "local",
                tracing.GEN_AI_REQUEST_MODEL: "small",
                "error.type": "TransientProviderError",
            },
        )
    ]
    assert done.attributes is not None
    assert done.attributes[tracing.GEN_AI_REQUEST_MODEL] == "big"
    assert done.status.status_code == StatusCode.UNSET


@pytest.mark.parametrize(
    "replies",
    [[transient()] * 3, [ProviderError("chat call answered 400: canary-text")]],
    ids=["no target answered", "rejected"],
)
async def test_a_failed_call_span_is_a_provider_error_without_the_message(
    exported_spans: InMemorySpanExporter, replies: list[object]
) -> None:
    rig = Rig(FakeChatClient(replies=replies))
    with pytest.raises(ProviderError):
        await rig.gateway.complete(CTX, request())
    done = one_span(exported_spans)
    assert done.attributes is not None
    assert done.attributes[tracing.FAILURE_CODE] == "provider_error"
    assert done.status.status_code == StatusCode.ERROR
    assert "canary" not in str(done.to_json())
