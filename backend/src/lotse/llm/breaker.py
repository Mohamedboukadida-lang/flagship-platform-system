"""A circuit breaker per provider (spec section 9).

Closed: calls go through, consecutive failures are counted. Open after `threshold` of them:
calls are refused, so the gateway moves straight to the fallback instead of waiting for
timeouts. After `cooldown_seconds`, half-open: one trial call goes through, and its outcome
closes the breaker or opens it again. State lives in the process; each replica learns on its
own, which is enough for one provider outage.
"""

import time
from collections.abc import Callable
from typing import Literal


class CircuitBreaker:
    def __init__(
        self,
        *,
        threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if threshold < 1 or cooldown_seconds <= 0:
            raise ValueError("threshold must be at least 1 and cooldown_seconds positive")
        self._threshold, self._cooldown, self._clock = threshold, cooldown_seconds, clock
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_running = False

    @property
    def state(self) -> Literal["closed", "open", "half_open"]:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at < self._cooldown:
            return "open"
        return "half_open"

    def allow(self) -> bool:
        """Whether a call may go out now. In half-open, True for one caller only, until that
        caller reports `success`, `failure` or `release`."""
        state = self.state
        if state == "closed":
            return True
        if state == "open" or self._trial_running:
            return False
        self._trial_running = True
        return True

    def success(self) -> None:
        self._failures, self._opened_at, self._trial_running = 0, None, False

    def failure(self) -> None:
        """A transient failure, after the caller's own retries."""
        self._trial_running = False
        if self._opened_at is not None:
            self._opened_at = self._clock()  # the trial failed: another full cooldown
            return
        self._failures += 1
        if self._failures >= self._threshold:
            self._opened_at = self._clock()

    def release(self) -> None:
        """The call ended in a way that says nothing about the provider's health (a rejected
        request, a cancellation): free the trial slot without counting anything."""
        self._trial_running = False
