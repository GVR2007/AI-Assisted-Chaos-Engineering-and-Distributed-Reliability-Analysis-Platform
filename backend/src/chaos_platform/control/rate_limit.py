"""Per-endpoint rate limits, tightest where the blast radius is largest.

The limits are per endpoint rather than global: a burst of reads must not
consume the budget that emergency stop needs, and injection must be harder
to repeat than a status check. They are also per principal, so one role
cannot exhaust another's allowance.

A sliding window rather than a fixed one: a fixed window lets twice the limit
through across a boundary, which for injection is the difference between one
fault and two.

The clock is injected. A limiter tested with ``time.sleep`` is a slow test
that still cannot reach the boundary cases.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

LOGGER: Final = logging.getLogger(__name__)

Clock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class RateLimit:
    """At most ``requests`` in any ``window_seconds``-long interval."""

    requests: int
    window_seconds: float

    def __post_init__(self) -> None:
        if self.requests < 1:
            raise ValueError("a rate limit must permit at least one request")
        if self.window_seconds <= 0:
            raise ValueError("a rate limit window must be positive")

    def describe(self) -> str:
        return f"{self.requests} per {self.window_seconds:g}s"


#: Endpoint names. Used as the limiter's key and in the safety log, so the
#: two always agree about what was limited.
INJECT: Final = "inject"
EMERGENCY_STOP: Final = "emergency_stop"
ABORT_RUN: Final = "abort_run"
READ: Final = "read"

#: Tightest on injection and emergency stop, per the task.
#:
#: Emergency stop is limited but deliberately the most generous of the
#: state-changing three: refusing an operator who is trying to stop a run
#: would be worse than the repetition the limit exists to prevent. It is
#: limited at all only so a stuck client cannot saturate the control plane.
DEFAULT_LIMITS: Final[dict[str, RateLimit]] = {
    INJECT: RateLimit(requests=5, window_seconds=60.0),
    EMERGENCY_STOP: RateLimit(requests=10, window_seconds=60.0),
    ABORT_RUN: RateLimit(requests=20, window_seconds=60.0),
    READ: RateLimit(requests=120, window_seconds=60.0),
}


#: Used only when a limiter declares no limits at all. Deliberately tight:
#: an endpoint nobody thought about should be awkward, not wide open.
FALLBACK_LIMIT: Final = RateLimit(requests=5, window_seconds=60.0)


class RateLimitExceeded(RuntimeError):
    """The caller has spent this endpoint's allowance."""

    def __init__(self, endpoint: str, limit: RateLimit, retry_after: float) -> None:
        super().__init__(
            f"{endpoint} is limited to {limit.describe()};"
            f" retry in {retry_after:.1f}s"
        )
        self.endpoint = endpoint
        self.limit = limit
        #: Seconds until the oldest request leaves the window. Whole seconds,
        #: rounded up, because Retry-After is an integer and rounding down
        #: would invite a retry that is refused again.
        self.retry_after = max(1, int(retry_after) + (retry_after % 1 > 0))


class RateLimiter:
    """Sliding-window limiter, keyed by endpoint and principal."""

    def __init__(
        self,
        limits: dict[str, RateLimit] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._limits = dict(DEFAULT_LIMITS if limits is None else limits)
        self._clock = clock if clock is not None else _monotonic
        self._seen: dict[tuple[str, str], deque[float]] = {}
        # The limiter is shared by every request the server handles.
        self._lock = threading.Lock()

    def limit_for(self, endpoint: str) -> RateLimit:
        """The limit for ``endpoint``.

        An endpoint with no declared limit falls back to the **strictest**
        limit this limiter knows, and to FALLBACK_LIMIT when it knows none.
        Forgetting to declare a limit must not silently mean unlimited, and
        falling back to the most permissive one would be nearly as bad.
        """
        declared = self._limits.get(endpoint)
        if declared is not None:
            return declared
        if not self._limits:
            return FALLBACK_LIMIT
        return min(
            self._limits.values(),
            key=lambda limit: limit.requests / limit.window_seconds,
        )

    def check(self, endpoint: str, actor: str) -> None:
        """Record one request, or raise if it would exceed the limit."""
        limit = self.limit_for(endpoint)
        now = self._clock()
        cutoff = now - limit.window_seconds
        key = (endpoint, actor)
        with self._lock:
            recent = self._seen.setdefault(key, deque())
            while recent and recent[0] <= cutoff:
                recent.popleft()
            if len(recent) >= limit.requests:
                oldest = recent[0]
                retry_after = oldest + limit.window_seconds - now
                LOGGER.warning(
                    "rate limit reached on %s for %s: %s",
                    endpoint,
                    actor,
                    limit.describe(),
                )
                raise RateLimitExceeded(endpoint, limit, retry_after)
            recent.append(now)

    def reset(self) -> None:
        """Forget every recorded request. Tests and a restarted process."""
        with self._lock:
            self._seen.clear()


def _monotonic() -> float:
    """A clock that cannot go backwards when the system time is adjusted."""
    import time

    return time.monotonic()
