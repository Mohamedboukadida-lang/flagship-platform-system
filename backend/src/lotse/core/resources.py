"""Process-wide clients, opened and closed by the app lifespan."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from opentelemetry import trace
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lotse.core import crypto, db, external_db, storage, traces
from lotse.core.auth import TokenVerifier
from lotse.core.events import EventStreams
from lotse.core.idempotency import Idempotency
from lotse.llm.client import OpenAICompatibleClient
from lotse.llm.embeddings import Embeddings
from lotse.llm.gateway import Gateway
from lotse.llm.ledger import SqlLedger
from lotse.llm.prompts import Prompts
from lotse.llm.rerank import CrossEncoder, LocalReranker, Reranker
from lotse.llm.tiers import TierConfig
from lotse.settings import Settings

log = logging.getLogger(__name__)


class Resources:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    platform_db: db.PlatformDB
    redis: Redis
    verifier: TokenVerifier
    objects: storage.ObjectStore
    prompts: Prompts
    reranker: Reranker | None = None
    events: EventStreams
    idempotency: Idempotency
    gateway: Gateway
    embeddings: Embeddings
    trace_writer: traces.TraceWriter
    # None when the settings name no key: the routes that need it answer 503.
    keyring: crypto.Keyring | None = None
    external_pools: external_db.Pools

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._clients: list[OpenAICompatibleClient] = []
        self._local_reranker: LocalReranker | None = None  # closed on stop
        self._tasks: set[asyncio.Task[None]] = set()
        self._writer_stop = asyncio.Event()
        self._writer: asyncio.Task[None] | None = None

    async def start(self) -> None:
        settings = self.settings
        # First: a missing prompt stops startup before any connection is opened.
        self.prompts = Prompts.load(settings.prompts_dir)
        if settings.rerank_model_dir is not None:
            # Configured but unreadable stops startup: a silent fallback would hide it.
            encoder = await asyncio.to_thread(
                CrossEncoder,
                settings.rerank_model_dir,
                max_tokens=settings.rerank_max_tokens,
                threads=settings.rerank_threads,
            )
            self.reranker = self._local_reranker = LocalReranker(encoder)
        # A key that is set but malformed stops startup; no key leaves data sources off.
        if crypto.key_configured(settings):
            self.keyring = crypto.build_keyring(settings)
        else:
            log.warning("no crypto key: data sources are not available")
        self.external_pools = external_db.Pools(
            allowed=settings.datasource_allowed_networks,
            timeout=settings.datasource_connect_timeout_seconds,
            size=settings.datasource_pool_size,
        )
        self.verifier = TokenVerifier(
            jwks_url=settings.oidc_jwks_url,
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
        )
        self.engine = db.create_engine(settings.database_url)
        self.session_factory = db.create_session_factory(self.engine)
        self.redis = Redis.from_url(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
        self.objects = storage.ObjectStore(storage.create_client(settings), settings.s3_bucket)
        self.platform_db = await db.PlatformDB.connect(settings.platform_database_url)
        self.events = EventStreams(self.redis, ttl_seconds=settings.chat_stream_ttl_seconds)
        self.idempotency = Idempotency(self.redis, ttl_seconds=settings.chat_stream_ttl_seconds)
        # Model clients open no connection until the first call.
        chat_clients = {
            name: OpenAICompatibleClient(
                provider.base_url, api_key=provider.api_key, timeout=provider.timeout_seconds
            )
            for name, provider in settings.llm_providers.items()
        }
        embed_client = OpenAICompatibleClient(
            settings.embed_base_url,
            api_key=settings.embed_api_key,
            timeout=settings.embed_timeout_seconds,
        )
        self._clients = [*chat_clients.values(), embed_client]
        self.gateway = Gateway(
            chat_clients, TierConfig.from_settings(settings), SqlLedger(self.session_factory)
        )
        self.embeddings = Embeddings(
            embed_client,
            model=settings.embed_model,
            document_prefix=settings.embed_document_prefix,
            query_prefix=settings.embed_query_prefix,
            batch_size=settings.embed_batch_size,
        )
        # Last: if anything above fails, stop() is not called, and no task is left running.
        traces.SPAN_BUFFER.install(trace.get_tracer_provider())
        self.trace_writer = traces.TraceWriter(self.session_factory)
        self._writer = asyncio.create_task(self.trace_writer.run(self._writer_stop))

    def spawn(self, work: Coroutine[Any, Any, None]) -> None:
        """Runs work that outlives its request, such as a chat turn (ADR 0011). Shutdown
        waits for it, then cancels what is left."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain(self) -> None:
        if not self._tasks:
            return
        _, pending = await asyncio.wait(self._tasks, timeout=self.settings.chat_drain_seconds)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        log.info("background work drained", extra={"cancelled": len(pending)})

    async def stop(self) -> None:
        # First: running work still needs the clients closed below.
        await self._drain()
        # Then the spans of that work, while the database is still open.
        if self._writer is not None:
            self._writer_stop.set()
            await self._writer
        for client in self._clients:
            await client.aclose()
        await self.external_pools.close()
        if self._local_reranker is not None:
            self._local_reranker.close()
        await self.platform_db.close()
        await self.redis.aclose()
        await self.engine.dispose()
