"""Task 12 acceptance: every severity resolves to the documented parameter.

The table below is transcribed from design section 8 (F12) independently of
the catalog, so a typo in one is caught by the other. If the catalog were the
only copy, a test reading it would assert only that it equals itself.

Section 8, verbatim:

  - Network latency: 1 = 50ms, 2 = 150ms, 3 = 300ms, 4 = 1000ms, 5 = 3000ms.
  - Connection interruption: 1 = 1% of connections aborted, 2 = 5%, 3 = 20%,
    4 = 50%, 5 = 100%.
  - Temporary unavailability (pause): 1 = 25% duty cycle, 2 = 50%,
    3 = continuous pause.
  - Service termination: 3 = SIGTERM with restart policy intact, 5 = SIGKILL
    with restart suspended for the fault duration. Not available below 3.
  - CPU contention: quota remaining 1 = 75%, 2 = 50%, 3 = 25%, 4 = 10%, 5 = 5%.
  - Memory contention: limit remaining 1 = 75%, 2 = 50%, 3 = 25%, 4 = 10%,
    5 = 5% of the original limit.
"""

from __future__ import annotations

import pytest

from chaos_platform.db.enums import FaultKind
from chaos_platform.faults import (
    CATALOG,
    MAXIMUM_SEVERITY,
    MINIMUM_SEVERITY,
    SeverityNotSupportedError,
    action_for,
    permitted_actions,
    severity_parameters,
)
from chaos_platform.faults.catalog import (
    ABORT_PERCENT,
    CPU_QUOTA_REMAINING_PERCENT,
    LATENCY_MS,
    MEMORY_LIMIT_REMAINING_PERCENT,
    PAUSE_DUTY_CYCLE_PERCENT,
    RESTART_INTACT,
    RESTART_POLICY,
    RESTART_SUSPENDED,
    SIGKILL,
    SIGNAL,
    SIGTERM,
)

# Transcribed from the design, not read from the catalog.
DOCUMENTED: dict[FaultKind, dict[int, dict[str, object]]] = {
    FaultKind.NETWORK_LATENCY: {
        1: {LATENCY_MS: 50},
        2: {LATENCY_MS: 150},
        3: {LATENCY_MS: 300},
        4: {LATENCY_MS: 1000},
        5: {LATENCY_MS: 3000},
    },
    FaultKind.CONNECTION_INTERRUPTION: {
        1: {ABORT_PERCENT: 1},
        2: {ABORT_PERCENT: 5},
        3: {ABORT_PERCENT: 20},
        4: {ABORT_PERCENT: 50},
        5: {ABORT_PERCENT: 100},
    },
    FaultKind.TEMPORARY_UNAVAILABILITY: {
        1: {PAUSE_DUTY_CYCLE_PERCENT: 25},
        2: {PAUSE_DUTY_CYCLE_PERCENT: 50},
        3: {PAUSE_DUTY_CYCLE_PERCENT: 100},
    },
    FaultKind.SERVICE_TERMINATION: {
        3: {SIGNAL: SIGTERM, RESTART_POLICY: RESTART_INTACT},
        5: {SIGNAL: SIGKILL, RESTART_POLICY: RESTART_SUSPENDED},
    },
    FaultKind.CPU_CONTENTION: {
        1: {CPU_QUOTA_REMAINING_PERCENT: 75},
        2: {CPU_QUOTA_REMAINING_PERCENT: 50},
        3: {CPU_QUOTA_REMAINING_PERCENT: 25},
        4: {CPU_QUOTA_REMAINING_PERCENT: 10},
        5: {CPU_QUOTA_REMAINING_PERCENT: 5},
    },
    FaultKind.MEMORY_CONTENTION: {
        1: {MEMORY_LIMIT_REMAINING_PERCENT: 75},
        2: {MEMORY_LIMIT_REMAINING_PERCENT: 50},
        3: {MEMORY_LIMIT_REMAINING_PERCENT: 25},
        4: {MEMORY_LIMIT_REMAINING_PERCENT: 10},
        5: {MEMORY_LIMIT_REMAINING_PERCENT: 5},
    },
}

EVERY_LEVEL = [
    pytest.param(kind, level, expected, id=f"{kind.value}-{level}")
    for kind, levels in DOCUMENTED.items()
    for level, expected in levels.items()
]


@pytest.mark.parametrize(("kind", "severity", "expected"), EVERY_LEVEL)
def test_each_documented_severity_resolves_to_its_parameter(
    kind: FaultKind, severity: int, expected: dict[str, object]
) -> None:
    """The acceptance criterion, one case per documented level per adapter."""
    assert severity_parameters(kind, severity) == expected


def test_the_transcription_covers_every_adapter() -> None:
    """Guards the table above: a missing adapter would silently test nothing."""
    assert set(DOCUMENTED) == set(FaultKind)
    assert set(DOCUMENTED) == set(CATALOG)


def test_cpu_and_memory_contention_are_both_covered() -> None:
    """Named in the acceptance criterion, because they are easy to conflate."""
    assert FaultKind.CPU_CONTENTION in DOCUMENTED
    assert FaultKind.MEMORY_CONTENTION in DOCUMENTED
    assert (
        DOCUMENTED[FaultKind.CPU_CONTENTION].keys()
        == DOCUMENTED[FaultKind.MEMORY_CONTENTION].keys()
    )
    # Same percentages, different parameter names: a copy-paste that reused
    # the CPU parameter name for memory would pass a looser check.
    for level in DOCUMENTED[FaultKind.CPU_CONTENTION]:
        cpu = severity_parameters(FaultKind.CPU_CONTENTION, level)
        memory = severity_parameters(FaultKind.MEMORY_CONTENTION, level)
        assert set(cpu) == {CPU_QUOTA_REMAINING_PERCENT}
        assert set(memory) == {MEMORY_LIMIT_REMAINING_PERCENT}
        assert list(cpu.values()) == list(memory.values())


def test_the_severity_scale_is_one_to_five() -> None:
    assert (MINIMUM_SEVERITY, MAXIMUM_SEVERITY) == (1, 5)


# --------------------------------------------------------------------------
# The two gaps the design leaves, decided deliberately.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("severity", [4, 5])
def test_temporary_unavailability_is_refused_above_three(severity: int) -> None:
    """3 is already a continuous pause, so 4 and 5 would duplicate it.

    Refusing is the allowlist reading: the design documents 1-3, so 4 and 5
    are not permitted rather than quietly equal to 3.
    """
    with pytest.raises(SeverityNotSupportedError) as caught:
        severity_parameters(FaultKind.TEMPORARY_UNAVAILABILITY, severity)

    assert "supports 1, 2, 3" in str(caught.value)


@pytest.mark.parametrize("severity", [1, 2, 4])
def test_service_termination_is_refused_outside_three_and_five(
    severity: int,
) -> None:
    """1 and 2 are "not available below 3"; 4 is simply not documented.

    Mapping 4 to SIGTERM would make 3 and 4 indistinguishable; mapping it to
    SIGKILL would escalate sooner than anyone asked. Both are worse than a
    refusal an operator can see.
    """
    with pytest.raises(SeverityNotSupportedError) as caught:
        severity_parameters(FaultKind.SERVICE_TERMINATION, severity)

    assert "supports 3, 5" in str(caught.value)


def test_the_adapters_with_gaps_are_exactly_these_two() -> None:
    """Pins the decision: closing a gap later must be deliberate."""
    incomplete = {
        kind: action.supported_severities
        for kind, action in CATALOG.items()
        if len(action.supported_severities) != MAXIMUM_SEVERITY
    }

    assert incomplete == {
        FaultKind.TEMPORARY_UNAVAILABILITY: (1, 2, 3),
        FaultKind.SERVICE_TERMINATION: (3, 5),
    }


@pytest.mark.parametrize("severity", [0, -1, 6, 99])
def test_a_severity_outside_the_scale_is_refused(severity: int) -> None:
    with pytest.raises(SeverityNotSupportedError) as caught:
        severity_parameters(FaultKind.NETWORK_LATENCY, severity)

    assert "outside the scale" in str(caught.value)


# --------------------------------------------------------------------------
# The catalog's own shape.
# --------------------------------------------------------------------------


def test_every_catalog_entry_declares_an_inverse() -> None:
    """An action nobody can undo has no business in the allowlist."""
    for kind, action in CATALOG.items():
        assert action.inverse.strip(), kind


def test_every_catalog_entry_declares_its_parameters() -> None:
    for kind, action in CATALOG.items():
        assert action.parameters, kind
        assert action.parameter_names, kind


def test_every_documented_value_names_a_declared_parameter() -> None:
    """A severity map naming a parameter the adapter does not accept would
    resolve to something validate_parameters then refuses."""
    for kind, action in CATALOG.items():
        for severity, values in action.severity_parameters.items():
            assert set(values) == action.parameter_names, (kind, severity)


def test_every_documented_value_is_inside_its_own_bounds() -> None:
    """The bounds must admit what the design documents, or severity 5 is
    permitted by the table and refused by the limit."""
    for kind in CATALOG:
        for severity in CATALOG[kind].supported_severities:
            # Raises if a documented value is out of bounds.
            from chaos_platform.faults import validate_parameters

            validate_parameters(kind, severity_parameters(kind, severity))


def test_the_catalog_cannot_be_edited_in_place() -> None:
    """The allowlist is the safety boundary; it is not a mutable global."""
    with pytest.raises(TypeError):
        CATALOG[FaultKind.NETWORK_LATENCY] = None  # type: ignore[index]


def test_a_severity_map_cannot_be_edited_in_place() -> None:
    action = action_for(FaultKind.NETWORK_LATENCY)

    with pytest.raises(TypeError):
        action.severity_parameters[1] = {}  # type: ignore[index]


def test_resolving_returns_a_copy_a_caller_cannot_use_to_edit_the_catalog() -> None:
    """A caller that mutates what it was handed must not reach the allowlist."""
    first = severity_parameters(FaultKind.NETWORK_LATENCY, 1)
    first[LATENCY_MS] = 999_999

    assert severity_parameters(FaultKind.NETWORK_LATENCY, 1)[LATENCY_MS] == 50


def test_permitted_actions_lists_the_whole_catalog_in_a_stable_order() -> None:
    listed = permitted_actions()

    assert set(listed) == set(FaultKind)
    assert list(listed) == sorted(listed, key=lambda kind: kind.value)
