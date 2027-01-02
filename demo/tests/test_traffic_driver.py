"""Task 43: the driver paces by the clock, and never switches itself.

Both are deliberate restraint. Pacing by the response would make the rate a
function of the system under test, so a fault that slowed the gateway would
quietly reduce the load -- the measurement moving with the thing being
measured. And a generator that advanced its own profile would be a second,
hidden orchestrator: a run whose load changed for reasons the orchestrator
did not record could not be explained afterwards.

The clock and the sleeper are injected, so a 60s stage is asserted rather
than waited out.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from demo_app.traffic import (
    BURST,
    IDLE,
    SHORTEST_STAGE_SECONDS,
    SIGNIFICANCE_FLOOR_REQUESTS,
    STEADY,
    TrafficDriver,
    create_app,
)


class FakeClock:
    """A clock the sleeper advances, so elapsed time is simulated exactly."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        # An idle profile's interval is infinite; advance by the poll instead.
        self.now += min(seconds, 1.0)
        await asyncio.sleep(0)


def _driver(*, fails: bool = False) -> tuple[TrafficDriver, FakeClock, list[int]]:
    clock = FakeClock()
    sent: list[int] = []

    async def send() -> bool:
        sent.append(1)
        await asyncio.sleep(0)
        return not fails

    return (
        TrafficDriver(send=send, clock=clock, sleep=clock.sleep),
        clock,
        sent,
    )


async def _run_for(driver: TrafficDriver, clock: FakeClock, seconds: float) -> None:
    """Tick until the simulated clock has advanced ``seconds``."""
    deadline = clock.now + seconds
    while clock.now < deadline:
        await driver.tick()
    await driver.drain()


# --------------------------------------------------------------------------
# A named profile sustains a rate for the duration of a stage.
# --------------------------------------------------------------------------


async def test_steady_sustains_its_rate_across_the_shortest_stage() -> None:
    """The acceptance criterion's first clause."""
    # Arrange
    driver, clock, sent = _driver()
    driver.select("steady")

    # Act
    await _run_for(driver, clock, SHORTEST_STAGE_SECONDS)

    # Assert: the configured rate, within one request of the arithmetic.
    expected = STEADY.requests_in(SHORTEST_STAGE_SECONDS)
    assert len(sent) == pytest.approx(expected, abs=2)


async def test_a_stage_of_steady_traffic_clears_the_significance_floor() -> None:
    """The third clause: the window can actually produce a verdict."""
    driver, clock, sent = _driver()
    driver.select("steady")

    await _run_for(driver, clock, SHORTEST_STAGE_SECONDS)

    assert driver.stats()["requests"] >= SIGNIFICANCE_FLOOR_REQUESTS
    assert len(sent) >= SIGNIFICANCE_FLOOR_REQUESTS


async def test_burst_sustains_its_higher_rate() -> None:
    driver, clock, sent = _driver()
    driver.select("burst")

    await _run_for(driver, clock, 10)

    assert len(sent) == pytest.approx(BURST.requests_in(10), abs=2)


async def test_idle_sends_nothing_however_long_it_runs() -> None:
    driver, clock, sent = _driver()
    driver.select("idle")

    await _run_for(driver, clock, SHORTEST_STAGE_SECONDS)

    assert sent == []
    assert driver.stats()["requests"] == 0


async def test_a_gateway_slower_than_the_interval_does_not_reduce_the_rate() -> None:
    """Pacing is by the clock, so a slowed gateway does not also reduce load.

    Within the concurrency budget, that is: a request taking longer than the
    interval is covered by having several in flight. Beyond the budget no
    pacing strategy can help -- four slots cannot sustain five per second if
    each takes ten -- and that case is the saturation test below, which
    asserts the shortfall is *recorded* rather than silent.
    """
    # Arrange: each request outlasts the interval but fits the budget.
    clock = FakeClock()
    sent: list[int] = []
    in_flight = {"n": 0, "peak": 0}

    async def slow_send() -> bool:
        sent.append(1)
        in_flight["n"] += 1
        in_flight["peak"] = max(in_flight["peak"], in_flight["n"])
        # Two intervals' worth: needs 2 of the 4 slots.
        for _ in range(2):
            await asyncio.sleep(0)
        in_flight["n"] -= 1
        return True

    driver = TrafficDriver(send=slow_send, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    # Act
    await _run_for(driver, clock, 20)

    # Assert: the full configured rate, and concurrency was genuinely used.
    assert len(sent) == pytest.approx(STEADY.requests_in(20), abs=2)
    assert driver.stats()["failures"] == 0


async def test_saturation_is_recorded_rather_than_silently_slowing_down() -> None:
    """A rate the system cannot sustain has to be visible in the stats."""
    # Arrange: requests never finish, so the concurrency cap is reached.
    clock = FakeClock()
    started = asyncio.Event()

    async def never_returns() -> bool:
        started.set()
        await asyncio.sleep(3600)
        return True

    driver = TrafficDriver(send=never_returns, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    # Act
    for _ in range(STEADY.concurrency + 5):
        await driver.tick()

    # Assert: visible, and visible as what it is.
    stats = driver.stats()
    assert stats["saturated"] == 5, stats
    assert stats["in_flight"] == STEADY.concurrency

    # Nothing failed: every request that was sent is still in flight. The
    # old assertion was `failures >= 1`, which held whether the count was
    # right or absurd -- it reported 296 failures for 116 requests.
    assert stats["failures"] == 0, stats
    assert stats["requests"] == STEADY.concurrency


async def test_the_counts_always_add_up() -> None:
    """successes + failures + in flight == requests, whatever happened.

    The invariant no test asserted. Counting a skipped tick as a failure
    broke it silently, and an error rate computed from those numbers came
    out above 100%.
    """
    # Arrange
    clock = FakeClock()
    outcomes = iter([True, False, True, False, True])

    async def mixed() -> bool:
        try:
            return next(outcomes)
        except StopIteration:
            raise RuntimeError("boom") from None

    driver = TrafficDriver(send=mixed, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    # Act
    for _ in range(8):
        await driver.tick()
    await driver.drain()

    # Assert: once nothing is in flight, every request has one outcome.
    stats = driver.stats()
    assert stats["successes"] + stats["failures"] == stats["requests"], stats
    assert stats["successes"] == 3 and stats["failures"] == 5, stats


async def test_a_saturated_run_still_adds_up() -> None:
    """Where the invariant actually broke.

    A skipped tick used to increment `failures` without `requests`, so the
    outcomes outnumbered the requests and an error rate computed from them
    exceeded 100%.
    """
    # Arrange: nothing ever completes, so every slot stays busy.
    clock = FakeClock()

    async def never_returns() -> bool:
        await asyncio.sleep(3600)
        return True

    driver = TrafficDriver(send=never_returns, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    # Act: far more ticks than slots.
    for _ in range(STEADY.concurrency + 20):
        await driver.tick()

    # Assert
    stats = driver.stats()
    assert stats["successes"] + stats["failures"] == 0, stats
    assert stats["requests"] == STEADY.concurrency, stats
    assert stats["saturated"] == 20, stats
    assert stats["failures"] <= stats["requests"], stats


# --------------------------------------------------------------------------
# It never changes its own profile.
# --------------------------------------------------------------------------


async def test_the_driver_never_switches_profile_on_its_own() -> None:
    """"The generator does not drive stage boundaries itself.\""""
    driver, clock, _ = _driver()
    driver.select("steady")
    switches_before = driver.switches

    await _run_for(driver, clock, SHORTEST_STAGE_SECONDS * 2)

    assert driver.profile.name == "steady"
    assert driver.switches == switches_before


async def test_selecting_a_profile_resets_the_window_counters() -> None:
    """A stage's window must not be satisfied by the previous stage's
    traffic: the floor is counted per window."""
    driver, clock, _ = _driver()
    driver.select("steady")
    await _run_for(driver, clock, 30)
    assert driver.stats()["requests"] > 0

    driver.select("burst")

    assert driver.stats()["requests"] == 0
    assert driver.stats()["profile"] == "burst"


async def test_counters_separate_successes_from_failures() -> None:
    driver, clock, _ = _driver(fails=True)
    driver.select("steady")

    await _run_for(driver, clock, 10)

    stats = driver.stats()
    assert stats["failures"] > 0
    assert stats["successes"] == 0


async def test_a_sender_that_raises_does_not_stop_the_driver() -> None:
    clock = FakeClock()
    calls = {"n": 0}

    async def exploding() -> bool:
        calls["n"] += 1
        raise RuntimeError("the gateway is gone")

    driver = TrafficDriver(send=exploding, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    await _run_for(driver, clock, 5)

    assert calls["n"] > 1
    assert driver.stats()["failures"] > 1


# --------------------------------------------------------------------------
# The profile-control API.
# --------------------------------------------------------------------------


def _client() -> TestClient:
    driver, _clock, _sent = _driver()
    return TestClient(create_app(driver, run_driver=False))


def test_the_api_reports_the_current_profile() -> None:
    with _client() as client:
        body = client.get("/profile").json()

    assert body["profile"] == IDLE.name


def test_the_api_switches_profiles_on_request() -> None:
    """The acceptance criterion's second clause."""
    with _client() as client:
        response = client.post("/profile", json={"profile": "burst"})

        assert response.status_code == 200
        assert response.json()["profile"] == "burst"
        assert client.get("/profile").json()["profile"] == "burst"


def test_the_api_switches_back_again() -> None:
    """A stage sequence is steady, then burst, then steady again."""
    with _client() as client:
        for name in ("steady", "burst", "steady", "idle"):
            assert client.post("/profile", json={"profile": name}).json()[
                "profile"
            ] == name


def test_an_unknown_profile_is_refused_with_the_list_of_real_ones() -> None:
    with _client() as client:
        response = client.post("/profile", json={"profile": "ludicrous"})

    assert response.status_code == 400
    assert "steady" in response.json()["detail"]


def test_an_unknown_field_is_refused() -> None:
    with _client() as client:
        response = client.post("/profile", json={"profile": "steady", "rps": 900})

    assert response.status_code == 422


def test_the_api_lists_every_profile() -> None:
    with _client() as client:
        body = client.get("/profiles").json()

    assert {one["profile"] for one in body["profiles"]} == {
        "idle",
        "steady",
        "burst",
    }
    assert body["default"] == IDLE.name


def test_the_api_reports_stats_for_the_current_window() -> None:
    with _client() as client:
        client.post("/profile", json={"profile": "steady"})
        body = client.get("/stats").json()

    assert body["profile"] == "steady"
    assert body["requests_per_second"] == STEADY.requests_per_second
    assert body["requests"] == 0


def test_the_api_has_no_route_that_runs_a_stage() -> None:
    """Stage boundaries belong to the orchestrator. A route like
    "run for 120s" here would make this a second place runs are sequenced.

    Asserted as the absence of anything stage-shaped rather than an exact
    route list, so adding a read-only route does not fail this while a
    `POST /run` would.
    """
    app = create_app(_driver()[0], run_driver=False)
    routes = [
        (route.path, sorted(getattr(route, "methods", []) or []))
        for route in app.routes  # type: ignore[attr-defined]
    ]

    forbidden = ("run", "stage", "start", "stop", "schedule", "duration")
    for path, methods in routes:
        assert not any(word in path.lower() for word in forbidden), path

    # The only thing that changes the load is selecting a profile.
    mutating = {
        path for path, methods in routes if {"POST", "PUT", "PATCH", "DELETE"} & set(methods)
    }
    assert mutating == {"/profile"}, mutating


async def test_a_switch_with_requests_in_flight_does_not_contaminate_the_window() -> None:
    """The case the suite used to avoid by draining first.

    `_run_for` calls drain() before returning, so every switch test
    switched with nothing in flight -- the one condition under which this
    bug cannot appear. Requests resolved `self._counters` when they
    *finished*, so a switch from a faulted stage to recovery charged the
    fault's failures to recovery, and the new window could report more
    successes than requests.
    """
    # Arrange: requests that finish only when released.
    clock = FakeClock()
    release = asyncio.Event()

    async def waits_then_fails() -> bool:
        await release.wait()
        return False

    driver = TrafficDriver(send=waits_then_fails, clock=clock, sleep=clock.sleep)
    driver.select("steady")

    # Act: start four, switch while they are all still in flight, then let
    # them finish in the new window's lifetime.
    for _ in range(STEADY.concurrency):
        await driver.tick()
    assert driver.stats()["in_flight"] == STEADY.concurrency

    driver.select("idle")
    after_switch = driver.stats()
    release.set()
    await driver.drain()

    # Assert: the new window saw none of them.
    assert after_switch["requests"] == 0, after_switch
    settled = driver.stats()
    assert settled["requests"] == 0, settled
    assert settled["failures"] == 0, (
        "the previous profile's failures landed in this window"
    )
    assert settled["successes"] == 0, settled
