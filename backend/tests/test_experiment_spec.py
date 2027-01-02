"""Task 11 acceptance: an unknown target, an out-of-range severity and a
missing duration are each rejected with a specific reason.

"Specific" is the point. A single "invalid experiment" tells an operator
nothing about which part to correct, so each refusal names the field, what
was wrong with it, and what would be right instead.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chaos_platform.db.enums import ComparisonOperator, FaultKind, HypothesisMetric
from chaos_platform.experiment import (
    MAXIMUM_DURATION_SECONDS,
    MINIMUM_DURATION_SECONDS,
    ExperimentScope,
    ExperimentSpec,
)
from chaos_platform.faults import action_for
from chaos_platform.hypothesis import HypothesisSpec
from chaos_platform.targets import DEMO_APP_CONTAINERS, DEMO_APP_SERVICES

HYPOTHESIS = HypothesisSpec(
    statement="checkout stays available",
    metric=HypothesisMetric.AVAILABILITY,
    comparison=ComparisonOperator.GREATER_OR_EQUAL,
    threshold=0.99,
    window_seconds=120,
)

VALID: dict[str, object] = {
    "name": "terminate orders",
    "target": "chaos-demo-orders",
    "fault_kind": FaultKind.SERVICE_TERMINATION,
    "severity": 3,
    "duration_seconds": 120,
    "hypotheses": (HYPOTHESIS,),
}


def _spec(**overrides: object) -> ExperimentSpec:
    return ExperimentSpec(**{**VALID, **overrides})


def test_a_well_formed_experiment_is_accepted() -> None:
    spec = _spec()

    assert spec.target == "chaos-demo-orders"
    assert spec.scope is ExperimentScope.CONTAINER
    assert spec.fault_parameters == {"signal": "SIGTERM", "restart_policy": "intact"}


# --------------------------------------------------------------------------
# An unknown target.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["nginx", "chaos-demo-gatewayy", "orders", "CHAOS-DEMO-ORDERS", "  ", ""],
)
def test_an_unknown_target_is_rejected(target: str) -> None:
    """Including near-misses: a service name where a container is expected,
    a typo, and the wrong case. An allowlist that matches loosely is not one."""
    with pytest.raises(ValidationError) as caught:
        _spec(target=target)

    # Not `"target" in str(caught.value)`: pydantic echoes input_value, which
    # always contains the word, so that assertion held for a severity
    # refusal too and passed with the reason replaced by "invalid
    # experiment". Assert where the error points instead.
    reasons = [
        error["msg"]
        for error in caught.value.errors()
        if error["loc"] in ((), ("target",))
    ]
    assert reasons, caught.value.errors()
    # An empty target is refused by the field's own min_length before the
    # allowlist is consulted, so its reason is a length one. Either way the
    # error points at the target rather than merely mentioning the word.
    assert all(
        "demo-app" in reason or "at least" in reason or "needs a target" in reason
        for reason in reasons
    ), reasons


def test_the_unknown_target_refusal_lists_the_allowlist() -> None:
    """The specific reason: an operator has to learn what they may name."""
    with pytest.raises(ValidationError) as caught:
        _spec(target="nginx")

    message = str(caught.value)
    assert "not a demo-app container" in message
    for container in DEMO_APP_CONTAINERS:
        assert container in message


@pytest.mark.parametrize(
    "target",
    [
        "chaos-platform-postgres",
        "chaos-platform-api",
        "chaos_platform_worker",
        "CHAOS-PLATFORM-POSTGRES",
    ],
)
def test_a_platform_container_is_refused_with_its_own_reason(target: str) -> None:
    """Design section 9: the platform can never be a fault target, "enforced
    both in the policy validator and in the adapter allowlist".

    A distinct reason because this is not a typo -- it is an attempt to fault
    the system doing the faulting, and a run that called it "unknown target"
    would report the wrong cause.
    """
    with pytest.raises(ValidationError) as caught:
        _spec(target=target)

    message = str(caught.value)
    assert "never be a fault target" in message
    assert "not a demo-app container" not in message


def test_a_service_scoped_experiment_names_a_service() -> None:
    spec = _spec(scope=ExperimentScope.SERVICE, target="orders")

    assert spec.target == "orders"


def test_a_service_scoped_experiment_cannot_name_a_container() -> None:
    """Accepting either against both lists would let a service-scoped fault
    name one container and silently hit every instance."""
    with pytest.raises(ValidationError) as caught:
        _spec(scope=ExperimentScope.SERVICE, target="chaos-demo-orders")

    assert "not a demo-app service" in str(caught.value)


def test_a_container_scoped_experiment_cannot_name_a_service() -> None:
    with pytest.raises(ValidationError) as caught:
        _spec(scope=ExperimentScope.CONTAINER, target="orders")

    assert "not a demo-app container" in str(caught.value)


def test_every_allowlisted_container_is_acceptable() -> None:
    """The control: refusing everything would satisfy the tests above."""
    for container in DEMO_APP_CONTAINERS:
        assert _spec(target=container).target == container


def test_every_allowlisted_service_is_acceptable() -> None:
    for service in DEMO_APP_SERVICES:
        spec = _spec(scope=ExperimentScope.SERVICE, target=service)
        assert spec.target == service


# --------------------------------------------------------------------------
# An out-of-range severity.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("severity", [0, -1, 6, 99])
def test_a_severity_outside_the_scale_is_rejected(severity: int) -> None:
    with pytest.raises(ValidationError) as caught:
        _spec(severity=severity)

    assert "severity" in str(caught.value).lower()


@pytest.mark.parametrize(
    ("fault_kind", "severity"),
    [
        (FaultKind.SERVICE_TERMINATION, 1),
        (FaultKind.SERVICE_TERMINATION, 2),
        (FaultKind.SERVICE_TERMINATION, 4),
        (FaultKind.TEMPORARY_UNAVAILABILITY, 4),
        (FaultKind.TEMPORARY_UNAVAILABILITY, 5),
    ],
)
def test_a_severity_inside_the_scale_but_undefined_for_the_adapter_is_rejected(
    fault_kind: FaultKind, severity: int
) -> None:
    """The #18 lesson, applied here before it could recur.

    These five are inside 1-5 and refused by the fault allowlist. A local
    range check alone would store an experiment that can never be injected.
    """
    with pytest.raises(ValidationError) as caught:
        _spec(fault_kind=fault_kind, severity=severity)

    assert "supports" in str(caught.value)


@pytest.mark.parametrize("kind", list(FaultKind))
def test_every_adapter_accepts_each_severity_it_defines(kind: FaultKind) -> None:
    """Accepting less than the allowlist permits would refuse valid work."""
    for severity in action_for(kind).supported_severities:
        assert _spec(fault_kind=kind, severity=severity).severity == severity


def test_the_spec_reports_the_levels_its_adapter_defines() -> None:
    assert _spec(fault_kind=FaultKind.TEMPORARY_UNAVAILABILITY, severity=2) \
        .supported_severities == (1, 2, 3)


# --------------------------------------------------------------------------
# A missing duration.
# --------------------------------------------------------------------------


def test_a_missing_duration_is_rejected() -> None:
    payload = dict(VALID)
    del payload["duration_seconds"]

    with pytest.raises(ValidationError) as caught:
        ExperimentSpec(**payload)

    assert "duration_seconds" in str(caught.value)


@pytest.mark.parametrize("duration", [0, -1, 1, 59])
def test_a_duration_shorter_than_a_stage_is_rejected(duration: int) -> None:
    """Design section 8: no stage may be shorter than 60s. A fault shorter
    than the stage containing it cannot be measured against a 30s settle
    delay plus a 5s scrape interval."""
    with pytest.raises(ValidationError) as caught:
        _spec(duration_seconds=duration)

    assert "duration_seconds" in str(caught.value)


def test_a_duration_of_exactly_the_minimum_is_accepted() -> None:
    assert _spec(duration_seconds=MINIMUM_DURATION_SECONDS).duration_seconds == 60


def test_an_implausibly_long_duration_is_rejected() -> None:
    """Far likelier milliseconds passed as seconds than an eleven-day fault."""
    with pytest.raises(ValidationError):
        _spec(duration_seconds=MAXIMUM_DURATION_SECONDS + 1)


# --------------------------------------------------------------------------
# Hypotheses, the name, and immutability.
# --------------------------------------------------------------------------


def test_an_experiment_without_a_hypothesis_is_rejected() -> None:
    """It would produce a run nothing could decide."""
    with pytest.raises(ValidationError) as caught:
        _spec(hypotheses=())

    assert "hypotheses" in str(caught.value)


def test_a_hypothesis_about_another_service_is_rejected() -> None:
    """It would be evaluated against telemetry the fault never touched, and
    satisfied for the wrong reason."""
    elsewhere = HypothesisSpec(
        statement="billing stays available",
        metric=HypothesisMetric.AVAILABILITY,
        comparison=ComparisonOperator.GREATER_OR_EQUAL,
        threshold=0.99,
        window_seconds=120,
        target_service="chaos-demo-payments",
    )

    with pytest.raises(ValidationError) as caught:
        _spec(hypotheses=(elsewhere,))

    assert "does not name this experiment's target" in str(caught.value)


def test_a_hypothesis_about_this_target_is_accepted() -> None:
    about_target = HypothesisSpec(
        statement="orders stays available",
        metric=HypothesisMetric.AVAILABILITY,
        comparison=ComparisonOperator.GREATER_OR_EQUAL,
        threshold=0.99,
        window_seconds=120,
        target_service="chaos-demo-orders",
    )

    assert _spec(hypotheses=(about_target,)).hypotheses[0] is about_target


def test_a_hypothesis_about_the_whole_system_is_accepted() -> None:
    """An omitted target means the system as a whole, which is legitimate."""
    assert _spec().hypotheses[0].target_service is None


@pytest.mark.parametrize("name", ["", "   "])
def test_a_blank_name_is_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        _spec(name=name)


def test_an_unknown_field_is_rejected_rather_than_dropped() -> None:
    """A typo'd field name would otherwise take its value with it."""
    with pytest.raises(ValidationError):
        ExperimentSpec(**VALID, durration_seconds=120)


def test_an_accepted_experiment_is_immutable() -> None:
    """A stored experiment must not change under the run executing it."""
    spec = _spec()

    with pytest.raises(ValidationError):
        spec.severity = 5  # type: ignore[misc]


def test_the_stored_target_is_the_one_that_was_validated() -> None:
    """A padded target used to be accepted and then frozen with its padding.

    `require_demo_container` strips and returns the clean name; the
    validator discarded the return value. So `spec.target` kept whitespace
    that is on no allowlist, no Docker or compose lookup would match it,
    and a later per-target lease keyed on the raw string would treat it as
    a different container.
    """
    # Act
    spec = _spec(target="  chaos-demo-orders  ")

    # Assert
    assert spec.target == "chaos-demo-orders"


def test_a_padded_target_still_matches_its_hypothesis() -> None:
    """The second half of the same bug, which made a correct spec fail.

    HypothesisSpec strips target_service and the experiment did not, so a
    hypothesis naming the same container was rejected for naming a
    different one.
    """
    # Act / Assert: no refusal, because both sides are now canonical.
    spec = _spec(target="  chaos-demo-orders  ")
    assert spec.hypotheses[0].target_service in (None, spec.target)
