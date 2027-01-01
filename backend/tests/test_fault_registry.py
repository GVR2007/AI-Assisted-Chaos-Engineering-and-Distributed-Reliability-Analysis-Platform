"""Task 12 acceptance: lookup rejects an unknown action and an out-of-bounds parameter.

An allowlist that admits any parameter for an admitted action is not a safety
boundary, so both halves are tested: the action must be in the catalog, and
every parameter must be inside the bounds the catalog declares for it.
"""

from __future__ import annotations

import pytest

from chaos_platform.db.enums import FaultKind
from chaos_platform.faults import (
    FaultNotPermittedError,
    MissingParameterError,
    ParameterOutOfBoundsError,
    ParameterTypeError,
    UnknownActionError,
    UnknownParameterError,
    action_for,
    resolve,
    severity_parameters,
    validate_parameters,
)
from chaos_platform.faults.catalog import (
    LATENCY_MS,
    MAXIMUM_LATENCY_MS,
    RESTART_INTACT,
    RESTART_POLICY,
    SIGNAL,
    SIGTERM,
)

# --------------------------------------------------------------------------
# An action outside the catalog.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action",
    [
        "delete_database",
        "network_latency ",
        "NETWORK_LATENCY",
        "",
        "rm -rf /",
        "kernel_panic",
    ],
)
def test_an_action_outside_the_catalog_is_refused(action: str) -> None:
    """Including near-misses: a trailing space or the wrong case is not a
    match, because a fuzzy match on an allowlist is not an allowlist."""
    with pytest.raises(UnknownActionError) as caught:
        action_for(action)

    assert "not a known fault action" in str(caught.value)


def test_the_refusal_lists_what_is_permitted() -> None:
    """An operator has to learn what they may ask for."""
    with pytest.raises(UnknownActionError) as caught:
        action_for("kernel_panic")

    for kind in FaultKind:
        assert kind.value in str(caught.value)


def test_a_known_action_is_accepted_by_enum_or_by_its_stored_string() -> None:
    """A persisted row and an API payload both arrive as text."""
    assert action_for(FaultKind.NETWORK_LATENCY).kind is FaultKind.NETWORK_LATENCY
    assert action_for("network_latency").kind is FaultKind.NETWORK_LATENCY


def test_every_refusal_shares_one_base_class() -> None:
    """A caller recording refusals in the safety log catches one type."""
    with pytest.raises(FaultNotPermittedError):
        action_for("kernel_panic")


# --------------------------------------------------------------------------
# A parameter outside its declared bounds.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("latency", [MAXIMUM_LATENCY_MS + 1, 10_000, 86_400_000])
def test_a_parameter_above_its_maximum_is_refused(latency: int) -> None:
    with pytest.raises(ParameterOutOfBoundsError) as caught:
        validate_parameters(FaultKind.NETWORK_LATENCY, {LATENCY_MS: latency})

    assert LATENCY_MS in str(caught.value)
    assert str(MAXIMUM_LATENCY_MS) in str(caught.value)


@pytest.mark.parametrize("latency", [0, -1, -3000])
def test_a_parameter_below_its_minimum_is_refused(latency: int) -> None:
    with pytest.raises(ParameterOutOfBoundsError):
        validate_parameters(FaultKind.NETWORK_LATENCY, {LATENCY_MS: latency})


def test_a_parameter_exactly_at_its_maximum_is_accepted() -> None:
    """The documented severity-5 value sits on the bound."""
    checked = validate_parameters(
        FaultKind.NETWORK_LATENCY, {LATENCY_MS: MAXIMUM_LATENCY_MS}
    )

    assert checked[LATENCY_MS] == MAXIMUM_LATENCY_MS


@pytest.mark.parametrize(
    ("kind", "parameters"),
    [
        (FaultKind.CONNECTION_INTERRUPTION, {"abort_percent": 101}),
        (FaultKind.TEMPORARY_UNAVAILABILITY, {"pause_duty_cycle_percent": 0}),
        (FaultKind.CPU_CONTENTION, {"cpu_quota_remaining_percent": 101}),
        (FaultKind.MEMORY_CONTENTION, {"memory_limit_remaining_percent": -5}),
    ],
)
def test_every_bounded_adapter_enforces_its_own_range(
    kind: FaultKind, parameters: dict[str, int]
) -> None:
    with pytest.raises(ParameterOutOfBoundsError):
        validate_parameters(kind, parameters)


def test_a_choice_outside_the_declared_set_is_refused() -> None:
    with pytest.raises(ParameterOutOfBoundsError) as caught:
        validate_parameters(
            FaultKind.SERVICE_TERMINATION,
            {SIGNAL: "SIGSTOP", RESTART_POLICY: RESTART_INTACT},
        )

    assert "SIGSTOP" in str(caught.value)


# --------------------------------------------------------------------------
# Types, absent parameters and unrecognised keys.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("latency", ["300", 300.5, None, [300]])
def test_a_parameter_of_the_wrong_type_is_refused(latency: object) -> None:
    with pytest.raises(ParameterTypeError):
        validate_parameters(FaultKind.NETWORK_LATENCY, {LATENCY_MS: latency})


def test_a_boolean_is_not_accepted_as_an_integer() -> None:
    """True is an int in Python and would pass a 1-100 bound as 1."""
    with pytest.raises(ParameterTypeError) as caught:
        validate_parameters(FaultKind.NETWORK_LATENCY, {LATENCY_MS: True})

    assert "boolean" in str(caught.value)


def test_an_absent_parameter_is_refused_rather_than_defaulted() -> None:
    """A missing delay must not become "no delay" or some built-in default."""
    with pytest.raises(MissingParameterError) as caught:
        validate_parameters(FaultKind.NETWORK_LATENCY, {})

    assert LATENCY_MS in str(caught.value)


def test_a_partially_supplied_action_is_refused() -> None:
    with pytest.raises(MissingParameterError) as caught:
        validate_parameters(FaultKind.SERVICE_TERMINATION, {SIGNAL: SIGTERM})

    assert RESTART_POLICY in str(caught.value)


def test_an_unrecognised_parameter_is_refused_rather_than_ignored() -> None:
    """Ignoring it would hand an adapter a key it might act on."""
    with pytest.raises(UnknownParameterError) as caught:
        validate_parameters(
            FaultKind.NETWORK_LATENCY, {LATENCY_MS: 300, "jitter_ms": 50}
        )

    assert "jitter_ms" in str(caught.value)


# --------------------------------------------------------------------------
# resolve(): severity plus optional narrowing.
# --------------------------------------------------------------------------


def test_resolving_without_overrides_is_the_documented_mapping() -> None:
    assert resolve(FaultKind.CPU_CONTENTION, 3) == severity_parameters(
        FaultKind.CPU_CONTENTION, 3
    )


def test_an_override_may_narrow_a_documented_value() -> None:
    """A shorter delay than the level's default is a legitimate request."""
    resolved = resolve(FaultKind.NETWORK_LATENCY, 5, {LATENCY_MS: 100})

    assert resolved[LATENCY_MS] == 100


def test_an_override_is_checked_against_the_same_bounds() -> None:
    """An override is not a way past the allowlist."""
    with pytest.raises(ParameterOutOfBoundsError):
        resolve(FaultKind.NETWORK_LATENCY, 1, {LATENCY_MS: MAXIMUM_LATENCY_MS + 1})


def test_an_override_cannot_introduce_an_undeclared_parameter() -> None:
    with pytest.raises(UnknownParameterError):
        resolve(FaultKind.NETWORK_LATENCY, 1, {"jitter_ms": 5})


def test_an_override_cannot_rescue_an_unsupported_severity() -> None:
    """The level is refused before any parameter is considered."""
    with pytest.raises(FaultNotPermittedError):
        resolve(FaultKind.SERVICE_TERMINATION, 1, {SIGNAL: SIGTERM})


def test_resolving_an_action_outside_the_catalog_is_refused() -> None:
    with pytest.raises(UnknownActionError):
        resolve("kernel_panic", 1)


@pytest.mark.parametrize("kind", list(FaultKind))
def test_every_adapter_resolves_at_each_severity_it_supports(
    kind: FaultKind,
) -> None:
    """End to end over the whole catalog: resolve then validate, no refusals."""
    for severity in action_for(kind).supported_severities:
        assert resolve(kind, severity)
