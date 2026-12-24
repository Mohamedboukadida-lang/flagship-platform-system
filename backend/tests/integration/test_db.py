"""The runtime engine, as lotse_app."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine


async def test_a_database_error_does_not_carry_the_statements_values(
    engine: AsyncEngine,
) -> None:
    # Errors are logged, and values are user content: a message, a title, a question.
    secret = "the user's private question"
    with pytest.raises(DBAPIError) as caught:
        async with engine.connect() as connection:
            await connection.execute(
                text("SELECT 1 / 0 WHERE CAST(:value AS text) IS NOT NULL"), {"value": secret}
            )
    assert "division by zero" in str(caught.value)
    assert secret not in str(caught.value)
