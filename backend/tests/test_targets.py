"""The target allowlist, which the validator and the adapter both read.

Design section 9 requires the platform's containers to be refused "both in
the policy validator and in the adapter allowlist, so a policy
misconfiguration alone cannot reach them". Two enforcement points, one list:
two copies is how a value comes to be right in one place and wrong in the
other, which is the defect filed as #18.
"""

from __future__ import annotations

import pytest
import yaml
from project_paths import DEMO_COMPOSE_FILE

from chaos_platform.targets import (
    DEMO_APP_CONTAINERS,
    DEMO_APP_SERVICES,
    PLATFORM_RESERVED_PREFIXES,
    SUPPORT_CONTAINERS,
    PlatformTargetRefused,
    TargetError,
    UnknownTargetError,
    require_demo_container,
    require_demo_service,
)


@pytest.mark.parametrize("container", sorted(DEMO_APP_CONTAINERS))
def test_every_demo_container_is_accepted(container: str) -> None:
    assert require_demo_container(container) == container


@pytest.mark.parametrize("service", sorted(DEMO_APP_SERVICES))
def test_every_demo_service_is_accepted(service: str) -> None:
    assert require_demo_service(service) == service


def test_the_two_lists_describe_the_same_six_things() -> None:
    """A container missing from one list is a target one check admits and
    the other refuses.

    Compared name by name, not counted. `len(a) == len(b) == 6` is true of
    any two unrelated six-name lists, so renaming chaos-demo-redis to
    chaos-demo-cache passed the whole suite.
    """
    assert len(DEMO_APP_CONTAINERS) == len(DEMO_APP_SERVICES)
    # The correspondence itself is asserted against the compose file in the
    # next test. A prefix rule cannot express it: the service demo-postgres
    # is the container chaos-demo-postgres, not chaos-demo-demo-postgres.


def test_the_allowlists_are_the_services_the_demo_actually_defines() -> None:
    """Read from docker-compose.yml, so a renamed service fails here.

    Both lists were hand-kept copies of the compose file with nothing
    tying them to it.
    """
    # Arrange
    compose = yaml.safe_load(DEMO_COMPOSE_FILE.read_text())
    services = compose["services"]

    # Act: the application services are the ones built from the demo image.
    built = {
        name
        for name, service in services.items()
        if isinstance(service.get("build"), dict) or "build" in service
    }
    backing = {
        name
        for name, service in services.items()
        if str(service.get("image", "")).startswith(("postgres", "redis"))
    }
    expected_services = built | backing

    # Assert
    assert DEMO_APP_SERVICES == expected_services, (
        f"allowlist {sorted(DEMO_APP_SERVICES)} != compose"
        f" {sorted(expected_services)}"
    )
    assert DEMO_APP_CONTAINERS == {
        services[name]["container_name"] for name in expected_services
    }


def test_a_container_name_is_not_a_service_name() -> None:
    """The lists must stay distinct, or the scope rule means nothing."""
    assert DEMO_APP_CONTAINERS & DEMO_APP_SERVICES == set()


@pytest.mark.parametrize("name", ["nginx", "postgres", "chaos-demo-gatewayy", "redis"])
def test_a_name_off_the_allowlist_is_refused(name: str) -> None:
    with pytest.raises(UnknownTargetError):
        require_demo_container(name)


@pytest.mark.parametrize("prefix", PLATFORM_RESERVED_PREFIXES)
def test_a_platform_container_is_refused_by_its_own_error(prefix: str) -> None:
    with pytest.raises(PlatformTargetRefused):
        require_demo_container(f"{prefix}-postgres")


def test_a_platform_refusal_is_not_an_unknown_target() -> None:
    """The distinction the design asks for, asserted on the types."""
    with pytest.raises(PlatformTargetRefused) as caught:
        require_demo_container("chaos-platform-postgres")

    assert not isinstance(caught.value, UnknownTargetError)
    assert isinstance(caught.value, TargetError)


def test_the_platform_check_ignores_case_and_surrounding_space() -> None:
    """A name is refused however it is spelled, not only lowercase."""
    for spelling in (
        "CHAOS-PLATFORM-POSTGRES",
        "  chaos-platform-api  ",
        "Chaos-Platform-Worker",
    ):
        with pytest.raises(PlatformTargetRefused):
            require_demo_container(spelling)


def test_the_platform_check_runs_before_the_allowlist_check() -> None:
    """Order matters: a platform name is not on the allowlist either, so
    checking the allowlist first would report the wrong reason."""
    with pytest.raises(PlatformTargetRefused):
        require_demo_service("chaos-platform-postgres")


@pytest.mark.parametrize("name", ["", "   ", "\t"])
def test_an_empty_target_is_refused(name: str) -> None:
    with pytest.raises(UnknownTargetError):
        require_demo_container(name)


def test_a_demo_name_is_accepted_with_surrounding_space() -> None:
    assert require_demo_container("  chaos-demo-orders  ") == "chaos-demo-orders"


def test_no_demo_target_sits_under_a_reserved_prefix() -> None:
    """Guards the guard: a demo container named chaos-platform-* would be
    permanently unfaultable."""
    for container in DEMO_APP_CONTAINERS:
        assert not container.startswith(PLATFORM_RESERVED_PREFIXES), container


# --------------------------------------------------------------------------
# What is deliberately not a target.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("container", sorted(SUPPORT_CONTAINERS))
def test_a_support_container_is_not_a_fault_target(container: str) -> None:
    """The Collector, Prometheus and the traffic driver are part of the demo
    stack, so their absence from the allowlist would otherwise read as an
    oversight.

    Faulting the first two blinds the run rather than testing anything, and
    faulting the third changes the measurement instead of the system under
    test.
    """
    with pytest.raises(UnknownTargetError):
        require_demo_container(container)


def test_the_support_containers_are_not_secretly_on_the_allowlist() -> None:
    assert SUPPORT_CONTAINERS & DEMO_APP_CONTAINERS == set()


def test_the_support_containers_are_the_ones_meant() -> None:
    """Named as literals, because the parametrised test above cannot fail.

    It asserts that a name absent from the allowlist is refused, which is
    true of every string on earth -- so emptying SUPPORT_CONTAINERS, or
    misspelling a name in it, passed.
    """
    assert SUPPORT_CONTAINERS == {
        "chaos-demo-otel-collector",
        "chaos-demo-prometheus",
        "chaos-demo-traffic",
    }


def test_every_support_container_is_demo_scoped() -> None:
    """Guards the list: a name that is not a demo container would be
    excluded from an allowlist it was never on, which proves nothing."""
    for container in SUPPORT_CONTAINERS:
        assert container.startswith("chaos-demo-"), container
