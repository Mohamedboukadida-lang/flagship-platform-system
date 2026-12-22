"""Process-wide clients, opened and closed by the app lifespan."""

import asyncio

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lotse.core import db, storage
from lotse.core.auth import TokenVerifier
from lotse.llm.prompts import Prompts
from lotse.llm.rerank import CrossEncoder, LocalReranker
from lotse.settings import Settings


class Resources:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    platform_db: db.PlatformDB
    redis: Redis
    verifier: TokenVerifier
    objects: storage.ObjectStore
    prompts: Prompts
    reranker: LocalReranker | None = None

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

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
            self.reranker = LocalReranker(encoder)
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

    async def stop(self) -> None:
        if self.reranker is not None:
            self.reranker.close()
        await self.platform_db.close()
        await self.redis.aclose()
        await self.engine.dispose()
