"""Connections as the runtime roles, shared by the isolation suites."""

from collections.abc import AsyncIterator

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.settings import Settings

from ..conftest import APP_PASSWORD, TEST_DB, dsn


@pytest.fixture
async def engine(settings: Settings, database: str) -> AsyncIterator[AsyncEngine]:
    engine = db.create_engine(settings.database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return db.create_session_factory(engine)


@pytest.fixture
async def app_conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(dsn("lotse_app", APP_PASSWORD, TEST_DB))
    yield conn
    await conn.close()
