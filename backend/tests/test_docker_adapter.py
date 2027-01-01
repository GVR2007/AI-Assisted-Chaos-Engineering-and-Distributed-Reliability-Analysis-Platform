"""Task 13: the Docker adapter, its refusals and its restores.

Every call the adapter makes goes through the socket proxy, so these tests
drive a real DockerSocketProxy over a fake daemon -- the proxy's allowlist is
in the path, which is the point of the design. An adapter tested against a
bare fake would not show that.
"""

from __future__ import annotations

import pytest

from chaos_platform.adapters import (
    DockerAdapter,
    Injection,
    InjectionFailed,
    RestoreFailed,
    UnsupportedFaultError,
    should_be_paused,
)
from chaos_platform.adapters.docker import (
    DUTY_CYCLE_PERIOD_SECONDS,
    ORIGINAL_RESTART_POLICY,
    RESTART_POLICY_NONE,
)
from chaos_platform.control import DockerSocketProxy
from chaos_platform.control.docker_proxy import DockerOperationRefused
from chaos_platform.db.enums import FaultKind
from chaos_platform.faults import severity_parameters
from chaos_platform.targets import PlatformTargetRefused, UnknownTargetError
from docker_fakes import FakeContainer, FakeDockerDaemon

ORDERS = "chaos-demo-orders"


def _adapter(
    containers: dict[str, FakeContainer] | None = None,
) -> tuple[DockerAdapter, FakeDockerDaemon]:
    daemon = FakeDockerDaemon(
        containers if containers is not None else {ORDERS: FakeContainer()}
    )
    return DockerAdapter(DockerSocketProxy(daemon)), daemon


def _terminate(severity: int) -> dict[str, object]:
    return severity_parameters(FaultKind.SERVICE_TERMINATION, severity)


def _pause(severity: int) -> dict[str, object]:
    return severity_parameters(FaultKind.TEMPORARY_UNAVAILABILITY, severity)


# --------------------------------------------------------------------------
# Refusals: the target allowlist, shared with the policy validator.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["nginx", "orders", "chaos-demo-gatewayy", "postgres", ""],
)
def test_a_target_off_the_allowlist_is_refused(target: str) -> None:
    adapter, daemon = _adapter()

    with pytest.raises(UnknownTargetError):
        adapter.inject(target, FaultKind.SERVICE_TERMINATION, _terminate(3))

    # Nothing was sent: a refusal costs no change.
    assert daemon.calls == []


@pytest.mark.parametrize(
    "target",
    ["chaos-platform-postgres", "chaos-platform-api", "CHAOS-PLATFORM-WORKER"],
)
def test_a_platform_container_is_refused_by_its_own_error(target: str) -> None:
    """Design section 9: enforced in the adapter allowlist as well as the
    policy validator, so a policy misconfiguration alone cannot reach them."""
    adapter, daemon = _adapter()

    with pytest.raises(PlatformTargetRefused):
        adapter.inject(target, FaultKind.SERVICE_TERMINATION, _terminate(3))

    assert daemon.calls == []


def test_a_platform_refusal_is_distinguishable_from_an_unknown_target() -> None:
    adapter, _ = _adapter()

    with pytest.raises(PlatformTargetRefused) as caught:
        adapter.inject("chaos-platform-postgres", FaultKind.SERVICE_TERMINATION, _terminate(3))

    assert not isinstance(caught.value, UnknownTargetError)


def test_a_fault_this_adapter_does_not_implement_is_refused() -> None:
    adapter, daemon = _adapter()

    with pytest.raises(UnsupportedFaultError) as caught:
        adapter.inject(ORDERS, FaultKind.NETWORK_LATENCY, {"latency_ms": 300})

    assert "network_latency" in str(caught.value)
    assert daemon.calls == []


def test_parameters_outside_the_allowlist_bounds_are_refused() -> None:
    """The adapter does not carry its own opinion -- it asks the allowlist."""
    adapter, daemon = _adapter()

    with pytest.raises(Exception) as caught:
        adapter.inject(
            ORDERS,
            FaultKind.TEMPORARY_UNAVAILABILITY,
            {"pause_duty_cycle_percent": 500},
        )

    assert "pause_duty_cycle_percent" in str(caught.value)
    assert daemon.calls == []


def test_the_proxy_refuses_an_operation_even_if_the_adapter_asks() -> None:
    """The allowlist is in the path, not advice the adapter may ignore."""
    proxy = DockerSocketProxy(FakeDockerDaemon({ORDERS: FakeContainer()}))

    with pytest.raises(DockerOperationRefused):
        proxy.request("POST", f"/containers/{ORDERS}/exec")


# --------------------------------------------------------------------------
# Service termination at severity 3: SIGTERM, restart policy intact.
# --------------------------------------------------------------------------


def test_severity_three_sends_sigterm_and_leaves_the_restart_policy() -> None:
    adapter, daemon = _adapter()

    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(3))

    assert daemon.containers[ORDERS].signals == ["SIGTERM"]
    assert daemon.containers[ORDERS].restart_policy == "unless-stopped"
    assert "/containers/chaos-demo-orders/update" not in daemon.paths()
    assert injection.restore_operation == "the supervisor restarts the container"


def test_severity_three_records_the_policy_it_found() -> None:
    adapter, _ = _adapter({ORDERS: FakeContainer(restart_policy="always")})

    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(3))

    assert injection.restore_state[ORIGINAL_RESTART_POLICY] == "always"


# --------------------------------------------------------------------------
# Service termination at severity 5: restart suspended, then SIGKILL.
# --------------------------------------------------------------------------


def test_severity_five_suspends_the_restart_policy_before_signalling() -> None:
    """Order matters: a supervisor that restarted the container between the
    signal and the policy change would make "restart suspended" untrue."""
    adapter, daemon = _adapter()

    adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(5))

    paths = daemon.paths()
    update = paths.index(f"/containers/{ORDERS}/update")
    kill = paths.index(f"/containers/{ORDERS}/kill")
    assert update < kill, paths
    assert daemon.containers[ORDERS].signals == ["SIGKILL"]
    assert daemon.containers[ORDERS].restart_policy == RESTART_POLICY_NONE


def test_severity_five_restores_the_original_policy_and_starts_it() -> None:
    adapter, daemon = _adapter({ORDERS: FakeContainer(restart_policy="always")})
    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(5))
    assert daemon.containers[ORDERS].running is False

    adapter.restore(injection)

    assert daemon.containers[ORDERS].restart_policy == "always"
    assert daemon.containers[ORDERS].running is True


def test_a_failed_signal_puts_the_restart_policy_back() -> None:
    """The fault did not happen, so the change that only supported it must
    not persist -- otherwise a failed injection silently disables a
    container's supervisor."""
    adapter, daemon = _adapter({ORDERS: FakeContainer(restart_policy="always")})
    daemon.fail_on.add(("POST", f"/containers/{ORDERS}/kill"))

    with pytest.raises(InjectionFailed):
        adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(5))

    assert daemon.containers[ORDERS].restart_policy == "always"


def test_restoring_a_running_container_does_not_start_it_again() -> None:
    """Safe to call twice: the state is read, not assumed."""
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(5))
    adapter.restore(injection)
    before = daemon.paths().count(f"/containers/{ORDERS}/start")

    adapter.restore(injection)

    assert daemon.paths().count(f"/containers/{ORDERS}/start") == before


def test_a_restore_that_cannot_reach_the_daemon_is_reported_as_such() -> None:
    """RestoreFailed, not InjectionFailed: something *is* still changed."""
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(5))
    daemon.fail_on.add(("GET", f"/containers/{ORDERS}/json"))

    with pytest.raises(RestoreFailed):
        adapter.restore(injection)


# --------------------------------------------------------------------------
# Temporary unavailability.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("severity", [1, 2, 3])
def test_pausing_works_at_every_severity_the_allowlist_defines(
    severity: int,
) -> None:
    adapter, daemon = _adapter()

    injection = adapter.inject(
        ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(severity)
    )

    assert daemon.containers[ORDERS].paused is True
    assert injection.restore_operation == "unpause the container"


def test_unpausing_restores_the_container() -> None:
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(3))

    adapter.restore(injection)

    assert daemon.containers[ORDERS].paused is False


def test_restoring_an_unpaused_container_is_a_no_op() -> None:
    """Docker refuses to unpause a running container, so the state is read."""
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(3))
    adapter.restore(injection)

    adapter.restore(injection)

    assert daemon.containers[ORDERS].paused is False


def test_a_pause_that_fails_is_reported_without_claiming_success() -> None:
    adapter, daemon = _adapter()
    daemon.fail_on.add(("POST", f"/containers/{ORDERS}/pause"))

    with pytest.raises(InjectionFailed):
        adapter.inject(ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(3))


# --------------------------------------------------------------------------
# The duty cycle.
# --------------------------------------------------------------------------


def test_a_full_duty_cycle_is_a_continuous_pause() -> None:
    assert all(should_be_paused(100, t) for t in (0, 1, 19, 20, 1000))


@pytest.mark.parametrize(
    ("percent", "elapsed", "expected"),
    [
        (25, 0.0, True),
        (25, 4.9, True),
        (25, 5.0, False),
        (25, 19.9, False),
        (25, 20.0, True),
        (50, 9.9, True),
        (50, 10.0, False),
    ],
)
def test_the_duty_cycle_boundaries(
    percent: int, elapsed: float, expected: bool
) -> None:
    """The boundary is where a `<` written for a `<=` hides."""
    assert should_be_paused(percent, elapsed) is expected


def test_a_twenty_five_percent_cycle_pauses_a_quarter_of_each_period() -> None:
    samples = [t / 10 for t in range(int(DUTY_CYCLE_PERIOD_SECONDS) * 10)]
    paused = sum(1 for t in samples if should_be_paused(25, t))

    assert paused == pytest.approx(len(samples) * 0.25, abs=1)


def test_applying_the_schedule_pauses_and_unpauses() -> None:
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(1))

    assert adapter.apply_schedule(injection, 0.0) is True
    assert daemon.containers[ORDERS].paused is True
    assert adapter.apply_schedule(injection, 10.0) is False
    assert daemon.containers[ORDERS].paused is False
    assert adapter.apply_schedule(injection, 21.0) is True
    assert daemon.containers[ORDERS].paused is True


def test_applying_the_schedule_twice_sends_nothing_the_second_time() -> None:
    """Docker refuses a second pause, so the current state is read first."""
    adapter, daemon = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.TEMPORARY_UNAVAILABILITY, _pause(1))
    adapter.apply_schedule(injection, 0.0)
    before = len(daemon.calls)

    adapter.apply_schedule(injection, 1.0)

    assert len(daemon.calls) == before + 1  # one inspect, no pause


def test_a_termination_has_no_duty_cycle() -> None:
    adapter, _ = _adapter()
    injection = adapter.inject(ORDERS, FaultKind.SERVICE_TERMINATION, _terminate(3))

    with pytest.raises(UnsupportedFaultError):
        adapter.apply_schedule(injection, 0.0)


# --------------------------------------------------------------------------
# The injection record itself.
# --------------------------------------------------------------------------


def test_an_injection_must_declare_how_it_is_undone() -> None:
    """An adapter that can cause a fault but not reverse it leaves the
    platform holding a change nobody can account for."""
    with pytest.raises(InjectionFailed):
        Injection(
            kind=FaultKind.SERVICE_TERMINATION,
            target=ORDERS,
            parameters={},
            restore_operation="   ",
        )


def test_an_injection_must_name_its_target() -> None:
    with pytest.raises(InjectionFailed):
        Injection(
            kind=FaultKind.SERVICE_TERMINATION,
            target="  ",
            parameters={},
            restore_operation="start it",
        )


def test_restoring_a_fault_this_adapter_does_not_implement_is_refused() -> None:
    adapter, _ = _adapter()
    foreign = Injection(
        kind=FaultKind.NETWORK_LATENCY,
        target=ORDERS,
        parameters={},
        restore_operation="remove the delay rule",
    )

    with pytest.raises(UnsupportedFaultError):
        adapter.restore(foreign)


def test_the_adapter_satisfies_the_interface() -> None:
    adapter, _ = _adapter()

    assert adapter.supported_kinds == {
        FaultKind.SERVICE_TERMINATION,
        FaultKind.TEMPORARY_UNAVAILABILITY,
    }
