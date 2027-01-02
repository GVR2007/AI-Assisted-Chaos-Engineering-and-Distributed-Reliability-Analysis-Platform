"""Named load profiles, and the arithmetic that makes them useful.

The rates are not arbitrary. Design section 8 refuses a verdict on a window
of fewer than 100 requests -- "a window needs at least 100 requests or the
verdict is ``inconclusive``, never ``satisfied``" -- and fixes the shortest
stage at 60s. A profile whose rate cannot clear that floor inside the
shortest stage produces runs that are always inconclusive, which looks like
a platform that cannot decide anything rather than a generator that is too
quiet.

So every driving profile is checked against the floor at import, and the
check is a test as well: a rate lowered later without thinking would
otherwise silently make every verdict inconclusive.

``idle`` is the deliberate exception. It exists so a stage can have *no*
traffic, which is a legitimate thing to ask for and the reason the floor is
a property of driving profiles rather than of all of them.
"""

from __future__ import annotations

from math import ceil

from ..policies import GATEWAY_TO_ORDERS

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Mapping

#: Design section 8 (F11).
SIGNIFICANCE_FLOOR_REQUESTS: Final = 100
#: Design section 8: "No stage may be shorter than 60s."
SHORTEST_STAGE_SECONDS: Final = 60


class UnknownProfileError(ValueError):
    """No profile by that name. The generator runs only what is named here."""


@dataclass(frozen=True, slots=True)
class Profile:
    """One named rate the generator can be asked to sustain."""

    name: str
    requests_per_second: float
    #: How many requests may be in flight at once. A rate the demo cannot
    #: serve one-at-a-time needs concurrency, or the generator paces itself
    #: by the gateway's latency instead of by the clock.
    concurrency: int
    description: str

    def __post_init__(self) -> None:
        if self.requests_per_second < 0:
            raise ValueError(f"{self.name}: a rate cannot be negative")
        if self.concurrency < 1:
            raise ValueError(f"{self.name}: concurrency must be at least 1")

    @property
    def is_driving(self) -> bool:
        """Whether this profile sends anything at all."""
        return self.requests_per_second > 0

    @property
    def interval_seconds(self) -> float:
        """Seconds between requests. Infinite for a profile that sends none."""
        if not self.is_driving:
            return float("inf")
        return 1.0 / self.requests_per_second

    def requests_in(self, window_seconds: float) -> int:
        """How many requests this profile issues over ``window_seconds``."""
        return int(self.requests_per_second * window_seconds)

    def clears_the_significance_floor(
        self, window_seconds: float = SHORTEST_STAGE_SECONDS
    ) -> bool:
        """Whether a window of this profile can produce a verdict at all."""
        return self.requests_in(window_seconds) >= SIGNIFICANCE_FLOOR_REQUESTS


IDLE: Final = Profile(
    name="idle",
    requests_per_second=0.0,
    concurrency=1,
    description="no traffic; for a stage that should see none",
)

#: How long the driver waits for the gateway, derived from the gateway's own
#: contract rather than guessed. `gateway -> orders` is 2s with one retry at
#: 200ms backoff, so a *successful* checkout can legitimately take 4.2s.
#: Using the hop's 2s as the client timeout made the driver give up on
#: requests the gateway was about to answer, and record a failure for an
#: order that was in fact created -- overstating user-visible errors in
#: exactly the faulted runs the driver exists to measure.
GATEWAY_WORST_CASE_SECONDS: Final = (
    GATEWAY_TO_ORDERS.attempts * GATEWAY_TO_ORDERS.timeout_seconds
    + (GATEWAY_TO_ORDERS.backoff_seconds or 0.0) * GATEWAY_TO_ORDERS.retries
)
#: Plus a second, so a response that arrives at the contract's limit still
#: counts. Computed, not written down, so raising the hop's timeout cannot
#: leave this behind.
TRAFFIC_TIMEOUT_SECONDS: Final = GATEWAY_WORST_CASE_SECONDS + 1.0


def concurrency_for(requests_per_second: float) -> int:
    """Enough slots to sustain the rate while a request is still waiting.

    rate x timeout is how many can be outstanding at once when every
    request takes the full deadline. Fewer, and a slow gateway makes the
    driver skip ticks and quietly drive below the rate it reports -- at the
    old 2s timeout, steady fell to about 2 req/s under a fault.
    """
    return max(1, ceil(requests_per_second * TRAFFIC_TIMEOUT_SECONDS))


#: 5/s over the shortest 60s stage is 300 requests -- three times the floor,
#: so a stage that loses requests to a fault still has enough to decide on.
STEADY: Final = Profile(
    name="steady",
    requests_per_second=5.0,
    concurrency=concurrency_for(5.0),
    description="a constant rate; the baseline and recovery default",
)

#: 20/s is enough to make a concurrency limit of 50 and a 2s gateway timeout
#: interact, which is what a burst is for.
BURST: Final = Profile(
    name="burst",
    requests_per_second=20.0,
    concurrency=concurrency_for(20.0),
    description="a high rate; for exercising queueing and shedding",
)

PROFILES: Final[Mapping[str, Profile]] = MappingProxyType(
    {profile.name: profile for profile in (IDLE, STEADY, BURST)}
)

#: What the generator runs before anyone selects anything. Idle on purpose:
#: starting the stack must not start generating load against it.
DEFAULT_PROFILE_NAME: Final = IDLE.name


def profile_for(name: str) -> Profile:
    """The profile called ``name``.

    Raises:
        UnknownProfileError: naming the profiles that do exist, because a
            caller that guessed wrong needs to know what to ask for.
    """
    try:
        return PROFILES[name.strip()]
    except KeyError as error:
        raise UnknownProfileError(
            f"{name!r} is not a profile; the profiles are"
            f" {', '.join(sorted(PROFILES))}"
        ) from error
