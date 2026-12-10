"""Connections as the runtime roles, shared by the isolation suites."""

from collections.abc import AsyncIterator

import asyncpg
import pytest

from ..conftest import APP_PASSWORD, TEST_DB, dsn


@pytest.fixture
async def app_conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(dsn("lotse_app", APP_PASSWORD, TEST_DB))
    yield conn
    await conn.close()
