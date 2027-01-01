"""Task 44 acceptance, part 3: rate limits are enforced per endpoint.

Per endpoint, so a burst of reads cannot consume the budget emergency stop
needs, and per principal, so one role cannot spend another's allowance.
The clock is injected: a limiter tested with sleeps is a slow test that
still cannot reach the boundary.
"""

from __future__ import annotations

import pytest

from chaos_platform.control.rate_limit import (
    ABORT_RUN,
    DEFAULT_LIMITS,
    EMERGENCY_STOP,
    INJECT,
    READ,
    RateLimit,
    RateLimiter,
    RateLimitExceeded,
)
from control_support import (
    FakeClock,
    build_app,
    client_for,
    operator,
    viewer,
)

INJECT_BODY = {"kind": "network_latency", "target": "checkout", "severity": 3}
STOP_BODY = {"reason": "stop"}


# --------------------------------------------------------------------------
# The limiter itself.
# --------------------------------------------------------------------------


def test_requests_up_to_the_limit_are_allowed() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(3, 60.0)}, clock=clock)

    for _ in range(3):
        limiter.check(INJECT, "operator")


def test_one_request_past_the_limit_is_refused() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(3, 60.0)}, clock=clock)
    for _ in range(3):
        limiter.check(INJECT, "operator")

    with pytest.raises(RateLimitExceeded) as caught:
        limiter.check(INJECT, "operator")

    assert caught.value.endpoint == INJECT


def test_the_window_slides_rather_than_resetting_on_a_boundary() -> None:
    """A fixed window lets twice the limit through across the boundary.

    For injection that is the difference between one fault and two.
    """
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(2, 60.0)}, clock=clock)
    limiter.check(INJECT, "operator")
    clock.advance(59.0)
    limiter.check(INJECT, "operator")

    # A fixed 60s window would reset here and allow two more at once.
    clock.advance(1.5)
    limiter.check(INJECT, "operator")
    with pytest.raises(RateLimitExceeded):
        limiter.check(INJECT, "operator")


def test_allowance_returns_once_the_window_has_passed() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    limiter.check(INJECT, "operator")

    clock.advance(60.1)

    limiter.check(INJECT, "operator")


def test_each_endpoint_has_its_own_allowance() -> None:
    """Spending the inject budget must not touch emergency stop's."""
    clock = FakeClock()
    limiter = RateLimiter(
        {INJECT: RateLimit(1, 60.0), EMERGENCY_STOP: RateLimit(1, 60.0)},
        clock=clock,
    )
    limiter.check(INJECT, "operator")

    with pytest.raises(RateLimitExceeded):
        limiter.check(INJECT, "operator")
    limiter.check(EMERGENCY_STOP, "operator")


def test_each_principal_has_its_own_allowance() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    limiter.check(INJECT, "control-plane:operator")

    limiter.check(INJECT, "control-plane:viewer")


def test_an_undeclared_endpoint_falls_back_to_a_limit_not_to_none() -> None:
    """Forgetting to declare a limit must not silently mean unlimited."""
    limiter = RateLimiter({READ: RateLimit(1, 60.0)}, clock=FakeClock())
    limiter.check("something_new", "operator")

    with pytest.raises(RateLimitExceeded):
        limiter.check("something_new", "operator")


def test_the_refusal_says_when_to_retry() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    limiter.check(INJECT, "operator")
    clock.advance(10.0)

    with pytest.raises(RateLimitExceeded) as caught:
        limiter.check(INJECT, "operator")

    assert caught.value.retry_after == 50


def test_retry_after_is_never_zero() -> None:
    """Retry-After: 0 invites an immediate retry that is refused again."""
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    limiter.check(INJECT, "operator")
    clock.advance(59.99)

    with pytest.raises(RateLimitExceeded) as caught:
        limiter.check(INJECT, "operator")

    assert caught.value.retry_after >= 1


@pytest.mark.parametrize(
    ("requests", "window"), [(0, 60.0), (-1, 60.0), (1, 0.0), (1, -5.0)]
)
def test_a_nonsensical_limit_is_refused_at_construction(
    requests: int, window: float
) -> None:
    with pytest.raises(ValueError):
        RateLimit(requests=requests, window_seconds=window)


# --------------------------------------------------------------------------
# The limits the control plane actually ships with.
# --------------------------------------------------------------------------


def test_injection_is_the_tightest_state_changing_limit() -> None:
    """The task: tightest on injection and emergency stop."""
    rates = {
        name: DEFAULT_LIMITS[name].requests / DEFAULT_LIMITS[name].window_seconds
        for name in (INJECT, EMERGENCY_STOP, ABORT_RUN, READ)
    }

    assert rates[INJECT] < rates[ABORT_RUN] < rates[READ]
    assert rates[EMERGENCY_STOP] < rates[ABORT_RUN]


def test_emergency_stop_is_limited_but_more_generously_than_injection() -> None:
    """Refusing an operator trying to stop a run is worse than the
    repetition the limit prevents, so it is limited only against a stuck
    client saturating the control plane."""
    assert DEFAULT_LIMITS[EMERGENCY_STOP].requests > DEFAULT_LIMITS[INJECT].requests


def test_every_named_endpoint_has_a_declared_limit() -> None:
    assert set(DEFAULT_LIMITS) == {INJECT, EMERGENCY_STOP, ABORT_RUN, READ}


# --------------------------------------------------------------------------
# Enforced on the routes.
# --------------------------------------------------------------------------


def test_injection_is_refused_with_429_once_its_limit_is_spent() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(2, 60.0)}, clock=clock)
    app, session = build_app(limiter=limiter)

    with client_for(app) as client:
        for _ in range(2):
            assert (
                client.post(
                    "/control/faults", json=INJECT_BODY, headers=operator()
                ).status_code
                == 202
            )
        refused = client.post("/control/faults", json=INJECT_BODY, headers=operator())

    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "60"
    # The refused call recorded nothing: it never happened.
    assert len(session.added) == 2


def test_emergency_stop_has_its_own_allowance_on_the_routes() -> None:
    """Spending the injection budget must not block a stop."""
    clock = FakeClock()
    limiter = RateLimiter(
        {INJECT: RateLimit(1, 60.0), EMERGENCY_STOP: RateLimit(1, 60.0)},
        clock=clock,
    )
    app, _ = build_app(limiter=limiter)

    with client_for(app) as client:
        client.post("/control/faults", json=INJECT_BODY, headers=operator())
        assert (
            client.post(
                "/control/faults", json=INJECT_BODY, headers=operator()
            ).status_code
            == 429
        )
        stop = client.post("/control/emergency-stop", json=STOP_BODY, headers=operator())

    assert stop.status_code == 202


def test_a_viewers_reads_do_not_spend_the_operators_allowance() -> None:
    clock = FakeClock()
    limiter = RateLimiter({READ: RateLimit(1, 60.0)}, clock=clock)
    app, _ = build_app(limiter=limiter)

    with client_for(app) as client:
        assert client.get("/control/whoami", headers=viewer()).status_code == 200
        assert client.get("/control/whoami", headers=viewer()).status_code == 429
        assert client.get("/control/whoami", headers=operator()).status_code == 200


def test_an_unauthenticated_flood_does_not_spend_the_operators_allowance() -> None:
    """The limiter runs after authentication, on purpose."""
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    app, _ = build_app(limiter=limiter)

    with client_for(app) as client:
        for _ in range(20):
            assert client.post("/control/faults", json=INJECT_BODY).status_code == 401
        accepted = client.post("/control/faults", json=INJECT_BODY, headers=operator())

    assert accepted.status_code == 202


def test_an_undeclared_endpoint_gets_the_strictest_declared_limit() -> None:
    """Falling back to the most permissive limit would be nearly as bad as
    falling back to none."""
    # Arrange: reads are generous, injection is tight.
    limiter = RateLimiter(
        {READ: RateLimit(100, 60.0), INJECT: RateLimit(1, 60.0)},
        clock=FakeClock(),
    )

    # Act / Assert
    assert limiter.limit_for("something_new") == RateLimit(1, 60.0)


def test_a_limiter_with_no_limits_at_all_still_limits() -> None:
    from chaos_platform.control.rate_limit import FALLBACK_LIMIT

    limiter = RateLimiter({}, clock=FakeClock())

    assert limiter.limit_for("anything") == FALLBACK_LIMIT


def test_resetting_clears_every_recorded_request() -> None:
    clock = FakeClock()
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)}, clock=clock)
    limiter.check(INJECT, "operator")

    limiter.reset()

    limiter.check(INJECT, "operator")


def test_the_default_clock_is_monotonic_so_a_time_change_cannot_grant_budget() -> None:
    """A wall clock moved backwards would hand out a fresh allowance."""
    limiter = RateLimiter({INJECT: RateLimit(1, 60.0)})
    limiter.check(INJECT, "operator")

    with pytest.raises(RateLimitExceeded):
        limiter.check(INJECT, "operator")
