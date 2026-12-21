"""Bounded retries for transient provider errors (spec section 9)."""

import asyncio
import random
from collections.abc import Awaitable, Callable

from lotse.llm.client import TransientProviderError


async def retry_transient[T](
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 4.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter: Callable[[float, float], float] = random.uniform,
) -> T:
    """`call()` up to `attempts` times while it raises TransientProviderError.

    Waits base_delay * 2^n with ±20 % jitter, at most max_delay. A `Retry-After` from the
    provider is waited exactly; one longer than max_delay is not waited at all: the error is
    raised at once, so the gateway can fall back instead of holding the request. Any other
    exception is raised at once.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    attempt = 1
    while True:
        try:
            return await call()
        except TransientProviderError as exc:
            if attempt >= attempts:
                raise
            if exc.retry_after is None:
                delay = min(max_delay, base_delay * 2 ** (attempt - 1) * jitter(0.8, 1.2))
            elif exc.retry_after <= max_delay:
                delay = exc.retry_after
            else:
                raise
        await sleep(delay)
        attempt += 1
