"""Task 43: the named profiles and the floor they have to clear.

Design section 8 refuses a verdict on a window of fewer than 100 requests
and fixes the shortest stage at 60s. A profile whose rate cannot clear that
inside the shortest stage produces runs that are always inconclusive -- which
reads as a platform that cannot decide anything, rather than as a generator
that is too quiet. So the arithmetic is asserted, not assumed.
"""

from __future__ import annotations

import pytest
from demo_app.traffic.profiles import TRAFFIC_TIMEOUT_SECONDS
from demo_app.policies import GATEWAY_TO_ORDERS

from demo_app.traffic import (
    BURST,
    DEFAULT_PROFILE_NAME,
    IDLE,
    PROFILES,
    SHORTEST_STAGE_SECONDS,
    SIGNIFICANCE_FLOOR_REQUESTS,
    STEADY,
    Profile,
    UnknownProfileError,
    profile_for,
)

DRIVING = [pytest.param(p, id=p.name) for p in (STEADY, BURST)]


def test_the_three_named_profiles_exist() -> None:
    """The task names steady, burst and idle."""
    assert set(PROFILES) == {"steady", "burst", "idle"}


def test_the_floor_and_the_shortest_stage_match_the_design() -> None:
    assert SIGNIFICANCE_FLOOR_REQUESTS == 100
    assert SHORTEST_STAGE_SECONDS == 60


@pytest.mark.parametrize("profile", DRIVING)
def test_every_driving_profile_clears_the_floor_in_the_shortest_stage(
    profile: Profile,
) -> None:
    """The acceptance criterion's third clause, as arithmetic.

    A rate lowered later without thinking would otherwise silently make
    every verdict inconclusive.
    """
    assert profile.requests_in(SHORTEST_STAGE_SECONDS) >= SIGNIFICANCE_FLOOR_REQUESTS


@pytest.mark.parametrize("profile", DRIVING)
def test_every_driving_profile_clears_the_floor_with_room_to_spare(
    profile: Profile,
) -> None:
    """A stage that loses requests to a fault still has enough to decide on.

    Exactly 100 would make any lost request fatal to the verdict.
    """
    assert profile.requests_in(SHORTEST_STAGE_SECONDS) >= (
        SIGNIFICANCE_FLOOR_REQUESTS * 2
    )


def test_steady_gives_three_hundred_requests_in_the_shortest_stage() -> None:
    assert STEADY.requests_in(SHORTEST_STAGE_SECONDS) == 300


def test_burst_gives_twelve_hundred_requests_in_the_shortest_stage() -> None:
    """Pinned to a literal, as steady is.

    Everything else about burst was asserted against BURST's own constant,
    so changing the rate from 20 to 6 passed the whole suite -- and 6 req/s
    is not a burst, it barely exceeds steady.
    """
    assert BURST.requests_per_second == 20.0
    assert BURST.requests_in(SHORTEST_STAGE_SECONDS) == 1200


def test_burst_is_faster_than_steady() -> None:
    """Otherwise the names mean nothing."""
    assert BURST.requests_per_second > STEADY.requests_per_second


def test_idle_sends_nothing() -> None:
    """A stage that should see no traffic is a legitimate thing to ask for,
    and the reason the floor is a property of driving profiles only."""
    assert IDLE.requests_per_second == 0
    assert IDLE.is_driving is False
    assert IDLE.requests_in(SHORTEST_STAGE_SECONDS) == 0
    assert IDLE.clears_the_significance_floor() is False


def test_the_default_profile_is_idle() -> None:
    """Bringing the stack up must not start generating load against it."""
    assert DEFAULT_PROFILE_NAME == "idle"
    assert profile_for(DEFAULT_PROFILE_NAME).is_driving is False


@pytest.mark.parametrize("profile", DRIVING)
def test_a_driving_profile_has_an_interval(profile: Profile) -> None:
    assert profile.interval_seconds == pytest.approx(
        1.0 / profile.requests_per_second
    )


def test_an_idle_profile_has_no_interval() -> None:
    assert IDLE.interval_seconds == float("inf")


@pytest.mark.parametrize("profile", DRIVING)
def test_a_driving_profile_allows_more_than_one_request_in_flight(
    profile: Profile,
) -> None:
    """A rate the demo cannot serve one-at-a-time needs concurrency, or the
    generator paces itself by the gateway's latency instead of the clock."""
    assert profile.concurrency > 1


@pytest.mark.parametrize("name", ["", "   ", "fast", "STEADY", "burst "])
def test_an_unknown_profile_is_refused(name: str) -> None:
    """`burst ` with a trailing space is stripped; the rest are refused."""
    if name.strip() in PROFILES:
        assert profile_for(name).name == name.strip()
        return
    with pytest.raises(UnknownProfileError) as caught:
        profile_for(name)
    assert "is not a profile" in str(caught.value)


def test_the_refusal_lists_the_profiles_that_exist() -> None:
    with pytest.raises(UnknownProfileError) as caught:
        profile_for("nope")

    for name in PROFILES:
        assert name in str(caught.value)


def test_a_negative_rate_is_refused() -> None:
    with pytest.raises(ValueError):
        Profile(name="backwards", requests_per_second=-1, concurrency=1, description="")


def test_concurrency_below_one_is_refused() -> None:
    with pytest.raises(ValueError):
        Profile(name="none", requests_per_second=1, concurrency=0, description="")


def test_the_profile_table_cannot_be_edited_in_place() -> None:
    with pytest.raises(TypeError):
        PROFILES["steady"] = IDLE  # type: ignore[index]


# --------------------------------------------------------------------------
# The driver's deadline against the gateway's contract
# --------------------------------------------------------------------------


def test_the_driver_waits_longer_than_the_gateway_can_legitimately_take() -> None:
    """Otherwise a success is recorded as a failure.

    `gateway -> orders` is 2s with one retry at 200ms backoff, so a
    checkout that succeeds can take 4.2s. The driver used to use the hop's
    own 2s as its client timeout, so under a latency fault it gave up on
    requests the gateway went on to answer 201 -- and counted them as
    user-visible errors, in precisely the runs being measured.
    """
    # Arrange: the worst case, from the policy rather than from a comment.
    worst_case = (
        GATEWAY_TO_ORDERS.attempts * GATEWAY_TO_ORDERS.timeout_seconds
        + (GATEWAY_TO_ORDERS.backoff_seconds or 0.0) * GATEWAY_TO_ORDERS.retries
    )

    # Assert
    assert worst_case == pytest.approx(4.2), worst_case
    assert TRAFFIC_TIMEOUT_SECONDS > worst_case, (
        f"the driver gives up at {TRAFFIC_TIMEOUT_SECONDS}s, before the"
        f" gateway's {worst_case}s worst case"
    )


def test_every_profile_can_sustain_its_rate_while_requests_are_outstanding() -> None:
    """Concurrency below rate x timeout means skipped ticks under a fault.

    At the old 2s timeout, steady had 4 slots where it needed 10, so a slow
    gateway silently dropped it to about 2 req/s while `/stats` went on
    reporting 5.
    """
    for profile in (STEADY, BURST):
        needed = profile.requests_per_second * TRAFFIC_TIMEOUT_SECONDS
        assert profile.concurrency >= needed, (
            f"{profile.name}: {profile.concurrency} slots for {needed} needed"
        )
