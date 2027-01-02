"""The generator itself: paced requests against the gateway.

Two design stances worth stating, because both are deliberate restraint:

* **It never changes its own profile.** The task is explicit -- "the
  generator does not drive stage boundaries itself". A generator that
  advanced its own profile would be a second, hidden orchestrator, and a run
  whose load changed for reasons the orchestrator did not record could not
  be explained afterwards.
* **It paces by the clock, not by the response.** Issuing the next request
  when the last one returns makes the rate a function of the system under
  test, so a fault that slows the gateway would also quietly reduce the load
  -- the measurement would move with the thing being measured.

The clock and the sleeper are injected, so pacing is asserted rather than
waited out.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

from .profiles import (
    DEFAULT_PROFILE_NAME,
    Profile,
    profile_for,
)

LOGGER: Final = logging.getLogger(__name__)

#: What one request to the gateway asks for. Fixed, so the load is about
#: rate rather than about varying payloads.
CHECKOUT_PAYLOAD: Final[dict[str, Any]] = {
    "sku": "demo-widget",
    "quantity": 1,
    "amount_cents": 1999,
}

Sender = Callable[[], Awaitable[bool]]
Clock = Callable[[], float]
Sleeper = Callable[[float], Awaitable[None]]


@dataclass
class ProfileCounters:
    """What one profile has done since it was selected."""

    requests: int = 0
    successes: int = 0
    failures: int = 0
    saturated: int = 0
    """Ticks that sent nothing because every slot was busy.

    Kept apart from ``failures`` because nothing failed. Counting a skipped
    tick as a failure made `failures / requests` exceed 1: over a simulated
    60s with a 2s hang, steady reported 116 requests and 296 failures, and
    an error rate of 255% for a run in which every request that was sent
    succeeded.
    """
    started_at: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "successes": self.successes,
            "failures": self.failures,
            "saturated": self.saturated,
        }


@dataclass
class TrafficDriver:
    """Sends requests at the selected profile's rate until stopped."""

    send: Sender
    clock: Clock
    sleep: Sleeper
    _profile: Profile = field(default_factory=lambda: profile_for(DEFAULT_PROFILE_NAME))
    _counters: ProfileCounters = field(default_factory=ProfileCounters)
    _switches: int = 0
    _in_flight: set[asyncio.Task[Any]] = field(default_factory=set)

    @property
    def profile(self) -> Profile:
        return self._profile

    @property
    def switches(self) -> int:
        """How many times a profile was selected. Only the API does this."""
        return self._switches

    def select(self, name: str) -> Profile:
        """Switch profile. The only way the load ever changes.

        Counters reset, because a stage's window must not be contaminated by
        the requests of the stage before it -- the significance floor is
        counted per window, and carrying a count over would satisfy it with
        somebody else's traffic.
        """
        chosen = profile_for(name)
        self._profile = chosen
        self._counters = ProfileCounters(started_at=self.clock())
        self._switches += 1
        LOGGER.info(
            "traffic profile is now %s at %s req/s",
            chosen.name,
            chosen.requests_per_second,
        )
        return chosen

    def stats(self) -> dict[str, Any]:
        """Everything the orchestrator needs to judge a window."""
        elapsed = max(0.0, self.clock() - self._counters.started_at)
        return {
            "profile": self._profile.name,
            "requests_per_second": self._profile.requests_per_second,
            "elapsed_seconds": round(elapsed, 3),
            "in_flight": len(self._in_flight),
            **self._counters.as_dict(),
        }

    async def tick(self) -> None:
        """Issue at most one request, then wait out this profile's interval.

        An idle profile waits without sending, so a profile change is picked
        up promptly rather than after a request that should not have
        happened.
        """
        profile = self._profile
        if not profile.is_driving:
            await self.sleep(IDLE_POLL_SECONDS)
            return
        if len(self._in_flight) < profile.concurrency:
            self._start_one()
        else:
            # Saturated: the demo cannot keep up with the configured rate.
            # Recorded rather than silently slowing down, so a rate that the
            # system cannot sustain is visible in the stats -- but under its
            # own name, because no request failed and none was even sent.
            self._counters.saturated += 1
            LOGGER.warning(
                "traffic at %s req/s is saturated with %d in flight",
                profile.requests_per_second,
                len(self._in_flight),
            )
        await self.sleep(profile.interval_seconds)

    def _start_one(self) -> None:
        # The window is captured here, at dispatch, and handed to the
        # request. Reading self._counters when the request *finishes* put
        # its outcome in whatever window was current by then, so a switch
        # from a faulted stage to recovery charged the fault's failures to
        # recovery -- the contamination select() says it prevents. With
        # burst's concurrency that is up to 16 responses crossing the
        # boundary, and the new window could report more successes than
        # requests.
        counters = self._counters
        counters.requests += 1
        task = asyncio.ensure_future(self._send_one(counters))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    async def _send_one(self, counters: ProfileCounters) -> None:
        try:
            ok = await self.send()
        except Exception as error:  # noqa: BLE001 - the driver must outlive the app
            counters.failures += 1
            LOGGER.warning(
                "traffic request failed: %s", type(error).__name__
            )
            return
        if ok:
            counters.successes += 1
        else:
            counters.failures += 1

    async def run_forever(self) -> None:
        """Tick until cancelled."""
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - never stop driving
                LOGGER.warning("traffic tick failed, continuing: %s", error)
                await self.sleep(IDLE_POLL_SECONDS)

    async def drain(self) -> None:
        """Wait for the requests already sent. Used when shutting down."""
        if self._in_flight:
            await asyncio.gather(*list(self._in_flight), return_exceptions=True)


#: How long an idle profile waits between checks. Short enough that a
#: profile change takes effect promptly, long enough not to spin.
IDLE_POLL_SECONDS: Final = 0.2
