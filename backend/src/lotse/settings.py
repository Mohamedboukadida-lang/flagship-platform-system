"""Configuration from the environment (prefix LOTSE_). No defaults for anything secret."""

import re
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import (
    BaseModel,
    Field,
    IPvAnyNetwork,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# Logical model tiers (spec section 9). Application code names a tier, never a model.
Tier = Literal["local", "cheap", "strong", "judge"]
TIERS: tuple[Tier, ...] = ("local", "cheap", "strong", "judge")


class LLMProvider(BaseModel):
    """An OpenAI-compatible endpoint."""

    base_url: str
    api_key: SecretStr | None = None  # Ollama needs none
    # Per network phase (connect, write, read). A 7B model on a CPU can take a while.
    timeout_seconds: float = Field(default=120.0, gt=0, le=600)


class LLMTarget(BaseModel):
    """One model on one provider, with its price in USD per million tokens."""

    provider: str
    model: str = Field(min_length=1, max_length=200)
    input_usd_per_mtok: Decimal = Field(default=Decimal(0), ge=0)
    output_usd_per_mtok: Decimal = Field(default=Decimal(0), ge=0)


def _ollama(model: str) -> list[LLMTarget]:
    return [LLMTarget(provider="ollama", model=model)]


# Owner decision 2026-12-21 (ADR 0009): Ollama serves every tier. The judge comes from
# another model family than the strong tier, so it does not grade its own family's habits.
DEFAULT_TIERS: dict[Tier, list[LLMTarget]] = {
    "local": _ollama("qwen2.5:3b"),
    "cheap": _ollama("qwen2.5:3b"),
    "strong": _ollama("qwen2.5:7b"),
    "judge": _ollama("llama3.1:8b"),
}


class StorageSettings(BaseSettings):
    """The object store. Also used alone by `python -m lotse.core.storage`."""

    # hide_input_in_errors, here and below: values in a settings error would show passwords
    # and keys (database URLs, provider keys), and startup errors reach the logs.
    model_config = SettingsConfigDict(
        env_prefix="LOTSE_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    s3_bucket: str
    s3_region: str = "eu-central-1"
    # Set locally (RustFS); unset in AWS, where the SDK finds the real endpoint.
    s3_endpoint_url: str | None = None
    # Set locally; unset in AWS, where the SDK uses the workload's role.
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    # The console's origin, e.g. http://localhost:5173. Set locally: `ensure-bucket` lets it
    # upload. Unset in AWS, where Terraform sets the bucket's CORS rule.
    console_url: str | None = None


_PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9]*$")


class Settings(StorageSettings):
    # "__" reaches into nested values, so a provider's key can come from its own variable
    # (a Secret) while the rest of LOTSE_LLM_PROVIDERS is plain configuration:
    # LOTSE_LLM_PROVIDERS__hosted__API_KEY sets llm_providers["hosted"].api_key.
    model_config = SettingsConfigDict(
        env_prefix="LOTSE_",
        env_file=".env",
        extra="ignore",
        env_nested_delimiter="__",
        hide_input_in_errors=True,
    )

    env: Literal["dev", "test", "demo", "prod"] = "dev"
    # Path prefix the API is served under, e.g. "/api" behind the ingress. Empty locally.
    api_prefix: str = Field(default="", pattern=r"^(/[a-z0-9-]+)*$")

    # SQLAlchemy URL for the lotse_app role (NOBYPASSRLS).
    database_url: str
    # asyncpg DSN for the lotse_platform role (membership resolution only).
    platform_database_url: str
    redis_url: str

    oidc_issuer: str
    oidc_jwks_url: str
    oidc_audience: str = "lotse-api"

    # OTLP/HTTP traces endpoint, e.g. http://otel-collector:4318/v1/traces. Unset: no export.
    otlp_endpoint: str | None = None

    # Jobs one worker process runs at the same time.
    worker_concurrency: int = Field(default=4, ge=1, le=32)

    # Embeddings (ADR 0005): an OpenAI-compatible endpoint, Ollama locally. The model and
    # the chunks.embedding column change together. nomic-embed-text expects task prefixes.
    embed_base_url: str = "http://localhost:11434/v1"
    embed_model: str = "nomic-embed-text"
    embed_api_key: SecretStr | None = None  # Ollama needs none
    embed_document_prefix: str = "search_document: "
    embed_query_prefix: str = "search_query: "
    embed_batch_size: int = Field(default=32, ge=1, le=256)
    embed_timeout_seconds: float = Field(default=60.0, gt=0, le=600)

    # Versioned prompts (llm/prompts.py), relative to the working directory: the repository
    # root locally, /app in the image.
    prompts_dir: Path = Path("prompts")

    # Retrieval (spec section 10). Turns are messages, user or assistant, newest last.
    rag_history_turns: int = Field(default=4, ge=0, le=20)
    # Time for the query rewrite before the raw question is used instead. The spec budgets
    # 300 ms for a hosted model; a 3B model on Ollama needs more, so measure and lower it.
    rag_rewrite_seconds: float = Field(default=3.0, gt=0, le=30)
    # Hits kept after reranking; the fused hits the reranker scores, each about 0.16 s on two
    # threads; and the time it gets before the fused order is kept instead. The spec's 250 ms
    # for 30 chunks is out of reach on two vCPUs (ADR 0010); slice 9 measures the trade-off.
    rag_rerank_keep: int = Field(default=6, ge=1, le=30)
    rag_rerank_candidates: int = Field(default=10, ge=1, le=30)
    rag_rerank_seconds: float = Field(default=2.5, gt=0, le=30)
    # Lowest top rerank score (the model's logit) worth answering from. Unset: no score-based
    # abstention until the golden set calibrates it on this model (slice 9).
    rag_abstain_threshold: float | None = None

    # Chat (spec section 7). A turn that runs longer ends with an error event. Its stream, and
    # the Idempotency-Key that can replay it, live a day. Keep-alives keep proxies from
    # closing a quiet stream. On shutdown, running turns get `chat_drain_seconds` to finish;
    # keep it below the pod's termination grace period.
    chat_turn_seconds: float = Field(default=180.0, gt=0, le=900)
    chat_stream_ttl_seconds: int = Field(default=86_400, ge=60, le=7 * 86_400)
    chat_keep_alive_seconds: float = Field(default=15.0, gt=0, le=60)
    chat_drain_seconds: float = Field(default=20.0, ge=0, le=120)

    # Cross-encoder reranker (llm/rerank.py): a directory with model.onnx and tokenizer.json,
    # from `make models` or the image. Unset: no reranker, the fused order stands.
    rerank_model_dir: Path | None = None
    rerank_threads: int = Field(default=2, ge=1, le=16)
    rerank_max_tokens: int = Field(default=512, ge=64, le=512)

    # Envelope encryption of tenant secrets (core/crypto.py, ADR 0020). `local` wraps the
    # tenants' data keys with LOTSE_CRYPTO_LOCAL_KEY, 32 random bytes in base64
    # (`python -m lotse.core.crypto new-local-key`): development, CI and tests. `kms` wraps
    # them with the KMS key LOTSE_CRYPTO_KMS_KEY_ID through the workload's role. Neither key has
    # a default; the keyring refuses to start without the one its provider needs.
    crypto_provider: Literal["local", "kms"] = "local"
    crypto_local_key: SecretStr | None = None
    crypto_kms_key_id: str | None = None
    crypto_kms_region: str = "eu-central-1"

    # Tenant databases (core/external_db.py, M5). An address that is not global (loopback,
    # private, link-local, metadata, ...) is refused unless it is inside one of these
    # networks, e.g. LOTSE_DATASOURCE_ALLOWED_NETWORKS='["127.0.0.1/32"]' for development.
    datasource_allowed_networks: list[IPvAnyNetwork] = Field(default_factory=list)
    # Connecting, and each statement while a source is checked.
    datasource_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # Connections per source and process; the generated reader role allows 5 in all.
    datasource_pool_size: int = Field(default=2, ge=1, le=5)

    # Chat models (ADR 0009). Both are JSON in the environment, e.g.
    # LOTSE_LLM_PROVIDERS='{"ollama": {"base_url": "http://ollama:11434/v1"}}'.
    # Each tier lists its targets in order: the first, then fallbacks.
    llm_providers: dict[str, LLMProvider] = Field(
        default_factory=lambda: {"ollama": LLMProvider(base_url="http://localhost:11434/v1")}
    )
    llm_tiers: dict[Tier, list[LLMTarget]] = Field(
        default_factory=lambda: {tier: list(targets) for tier, targets in DEFAULT_TIERS.items()}
    )
    # The day the prices in llm_tiers were checked. Local models cost nothing.
    llm_prices_as_of: date = date(2026, 12, 21)

    @model_validator(mode="after")
    def _provider_names_survive_the_environment(self) -> Self:
        # Variable names are case-folded, so "OpenAI" could never receive its key.
        for name in self.llm_providers:
            if not _PROVIDER_NAME.fullmatch(name):
                raise ValueError(
                    f"llm_providers: name {name!r} must be lower-case letters and digits"
                )
        return self

    @model_validator(mode="after")
    def _every_tier_has_a_known_target(self) -> Self:
        for tier in TIERS:
            targets = self.llm_tiers.get(tier)
            if not targets:
                raise ValueError(f"llm_tiers: tier {tier!r} has no model")
            for target in targets:
                if target.provider not in self.llm_providers:
                    raise ValueError(
                        f"llm_tiers: tier {tier!r} names unknown provider {target.provider!r}"
                    )
        return self

    @model_validator(mode="after")
    def _rerank_keeps_no_more_than_it_scores(self) -> Self:
        if self.rag_rerank_keep > self.rag_rerank_candidates:
            raise ValueError("rag_rerank_keep must not exceed rag_rerank_candidates")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


class RetentionSettings(BaseSettings):
    """What the daily retention job needs (`python -m lotse.core.traces prune`)."""

    model_config = SettingsConfigDict(
        env_prefix="LOTSE_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    platform_database_url: str
    # Spans older than this are deleted (spec section 13: 7 days).
    trace_retention_days: int = Field(default=7, ge=1, le=90)


class MigrationSettings(BaseSettings):
    """What migrations and the seed need: the admin URL and nothing else."""

    model_config = SettingsConfigDict(
        env_prefix="LOTSE_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    migrations_database_url: str


class ShopSettings(MigrationSettings):
    """The demo shop database (`python -m lotse.shop`): the admin URL and the password of its
    reader roles. Letters, digits and underscores only, since it is written into SQL."""

    shop_reader_password: SecretStr

    @field_validator("shop_reader_password")
    @classmethod
    def _plain_password(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[A-Za-z0-9_]{8,128}", value.get_secret_value()):
            raise ValueError("use 8 to 128 letters, digits and underscores")
        return value
