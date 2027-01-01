"""The declarative catalog of permitted fault actions.

This module is the allowlist. An action that is not described here is one the
system will never execute, and a parameter outside the bounds declared here
is one it will never pass to an adapter. Both halves matter: an allowlist
that admits any parameter for an admitted action is not a safety boundary.

Everything is data. The severity mapping, the parameter bounds and the
inverse operation each adapter must be able to perform are declared together,
so the catalog can be read as the answer to "what can this system do to my
infrastructure, and how far".

Severity is 1 to 5 and comes from design section 8 (F12). Two adapters
document fewer than five levels, and this catalog is **literal** about that
rather than inventing the rest:

* **Temporary unavailability** is documented at 1, 2 and 3, where 3 is a
  continuous pause. There is nothing more severe than continuous, so 4 and 5
  would either duplicate 3 -- making the severity scale lie about the
  difference -- or mean something nobody specified. They are refused.
* **Service termination** is documented at 3 (SIGTERM, restart policy intact)
  and 5 (SIGKILL, restart suspended), with "not available below 3". 4 is not
  documented. Mapping it to either neighbour would make two levels
  indistinguishable or escalate to SIGKILL sooner than anyone asked, so it is
  refused too.

Refusing an undocumented level is the conservative reading: this is an
allowlist, so silence means no. Both gaps are asserted by tests, so closing
one later is a deliberate change rather than a drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Mapping

from ..db.enums import FaultKind

#: The severity scale, inclusive. Policy caps it at 3 by default (section 8);
#: that cap is a policy decision and is enforced elsewhere, not here.
MINIMUM_SEVERITY: Final = 1
MAXIMUM_SEVERITY: Final = 5
SEVERITY_RANGE: Final = range(MINIMUM_SEVERITY, MAXIMUM_SEVERITY + 1)

SIGTERM: Final = "SIGTERM"
SIGKILL: Final = "SIGKILL"
RESTART_INTACT: Final = "intact"
RESTART_SUSPENDED: Final = "suspended"


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    """One parameter an adapter accepts, and the range it accepts it in."""

    name: str
    kind: type
    unit: str
    description: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] | None = None

    def describe_bounds(self) -> str:
        if self.choices is not None:
            return " or ".join(self.choices)
        return f"{self.minimum} to {self.maximum} {self.unit}"


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """One permitted fault action: its parameters, limits and severity map."""

    kind: FaultKind
    summary: str
    #: What the adapter must do to undo this action. Declared here so the
    #: catalog cannot admit an action nobody can reverse.
    inverse: str
    parameters: tuple[ParameterSpec, ...]
    #: Severity level to the exact parameters section 8 documents for it.
    #: A level that is absent is a level this adapter does not support.
    severity_parameters: Mapping[int, Mapping[str, object]]

    @property
    def parameter_names(self) -> frozenset[str]:
        return frozenset(parameter.name for parameter in self.parameters)

    @property
    def supported_severities(self) -> tuple[int, ...]:
        return tuple(sorted(self.severity_parameters))


def _frozen(mapping: dict[int, dict[str, object]]) -> Mapping[int, Mapping[str, object]]:
    """Make a severity map read-only, so the catalog cannot be edited in place."""
    return MappingProxyType(
        {level: MappingProxyType(dict(values)) for level, values in mapping.items()}
    )


LATENCY_MS: Final = "latency_ms"
ABORT_PERCENT: Final = "abort_percent"
PAUSE_DUTY_CYCLE_PERCENT: Final = "pause_duty_cycle_percent"
SIGNAL: Final = "signal"
RESTART_POLICY: Final = "restart_policy"
CPU_QUOTA_REMAINING_PERCENT: Final = "cpu_quota_remaining_percent"
MEMORY_LIMIT_REMAINING_PERCENT: Final = "memory_limit_remaining_percent"

#: The largest delay section 8 documents. The bound is the documented
#: maximum, not a round number above it: an allowlist that admits more than
#: the design permits is not enforcing the design.
MAXIMUM_LATENCY_MS: Final = 3000
MINIMUM_PERCENT: Final = 1
MAXIMUM_PERCENT: Final = 100


NETWORK_LATENCY = ActionSpec(
    kind=FaultKind.NETWORK_LATENCY,
    summary="Delay every packet to or from the target.",
    inverse="remove the delay rule",
    parameters=(
        ParameterSpec(
            name=LATENCY_MS,
            kind=int,
            unit="milliseconds",
            description="delay added to each packet",
            minimum=1,
            maximum=MAXIMUM_LATENCY_MS,
        ),
    ),
    severity_parameters=_frozen(
        {
            1: {LATENCY_MS: 50},
            2: {LATENCY_MS: 150},
            3: {LATENCY_MS: 300},
            4: {LATENCY_MS: 1000},
            5: {LATENCY_MS: 3000},
        }
    ),
)

CONNECTION_INTERRUPTION = ActionSpec(
    kind=FaultKind.CONNECTION_INTERRUPTION,
    summary="Abort a proportion of the target's connections.",
    inverse="remove the abort rule",
    parameters=(
        ParameterSpec(
            name=ABORT_PERCENT,
            kind=int,
            unit="percent of connections",
            description="share of connections aborted",
            minimum=MINIMUM_PERCENT,
            maximum=MAXIMUM_PERCENT,
        ),
    ),
    severity_parameters=_frozen(
        {
            1: {ABORT_PERCENT: 1},
            2: {ABORT_PERCENT: 5},
            3: {ABORT_PERCENT: 20},
            4: {ABORT_PERCENT: 50},
            5: {ABORT_PERCENT: 100},
        }
    ),
)

TEMPORARY_UNAVAILABILITY = ActionSpec(
    kind=FaultKind.TEMPORARY_UNAVAILABILITY,
    summary="Pause the target on a duty cycle; at 100 percent it stays paused.",
    inverse="resume the target",
    parameters=(
        ParameterSpec(
            name=PAUSE_DUTY_CYCLE_PERCENT,
            kind=int,
            unit="percent of the interval paused",
            description="share of each interval the target is paused",
            minimum=MINIMUM_PERCENT,
            maximum=MAXIMUM_PERCENT,
        ),
    ),
    # 4 and 5 are absent on purpose: 3 is already a continuous pause.
    severity_parameters=_frozen(
        {
            1: {PAUSE_DUTY_CYCLE_PERCENT: 25},
            2: {PAUSE_DUTY_CYCLE_PERCENT: 50},
            3: {PAUSE_DUTY_CYCLE_PERCENT: 100},
        }
    ),
)

SERVICE_TERMINATION = ActionSpec(
    kind=FaultKind.SERVICE_TERMINATION,
    summary="Signal the target process, optionally suspending its restart.",
    inverse="restore the restart policy and let the supervisor start it",
    parameters=(
        ParameterSpec(
            name=SIGNAL,
            kind=str,
            unit="signal",
            description="the signal delivered to the target",
            choices=(SIGTERM, SIGKILL),
        ),
        ParameterSpec(
            name=RESTART_POLICY,
            kind=str,
            unit="policy",
            description="whether the supervisor may restart the target",
            choices=(RESTART_INTACT, RESTART_SUSPENDED),
        ),
    ),
    # 1, 2 are "not available below 3"; 4 is simply not documented.
    severity_parameters=_frozen(
        {
            3: {SIGNAL: SIGTERM, RESTART_POLICY: RESTART_INTACT},
            5: {SIGNAL: SIGKILL, RESTART_POLICY: RESTART_SUSPENDED},
        }
    ),
)

CPU_CONTENTION = ActionSpec(
    kind=FaultKind.CPU_CONTENTION,
    summary="Reduce the CPU quota left to the target.",
    inverse="restore the original CPU quota",
    parameters=(
        ParameterSpec(
            name=CPU_QUOTA_REMAINING_PERCENT,
            kind=int,
            unit="percent of the original quota",
            description="CPU quota the target keeps",
            minimum=MINIMUM_PERCENT,
            maximum=MAXIMUM_PERCENT,
        ),
    ),
    severity_parameters=_frozen(
        {
            1: {CPU_QUOTA_REMAINING_PERCENT: 75},
            2: {CPU_QUOTA_REMAINING_PERCENT: 50},
            3: {CPU_QUOTA_REMAINING_PERCENT: 25},
            4: {CPU_QUOTA_REMAINING_PERCENT: 10},
            5: {CPU_QUOTA_REMAINING_PERCENT: 5},
        }
    ),
)

MEMORY_CONTENTION = ActionSpec(
    kind=FaultKind.MEMORY_CONTENTION,
    summary="Reduce the memory limit left to the target.",
    inverse="restore the original memory limit",
    parameters=(
        ParameterSpec(
            name=MEMORY_LIMIT_REMAINING_PERCENT,
            kind=int,
            unit="percent of the original limit",
            description="memory limit the target keeps",
            minimum=MINIMUM_PERCENT,
            maximum=MAXIMUM_PERCENT,
        ),
    ),
    severity_parameters=_frozen(
        {
            1: {MEMORY_LIMIT_REMAINING_PERCENT: 75},
            2: {MEMORY_LIMIT_REMAINING_PERCENT: 50},
            3: {MEMORY_LIMIT_REMAINING_PERCENT: 25},
            4: {MEMORY_LIMIT_REMAINING_PERCENT: 10},
            5: {MEMORY_LIMIT_REMAINING_PERCENT: 5},
        }
    ),
)


#: The catalog. Nothing outside this mapping is executable.
CATALOG: Final[Mapping[FaultKind, ActionSpec]] = MappingProxyType(
    {
        action.kind: action
        for action in (
            NETWORK_LATENCY,
            CONNECTION_INTERRUPTION,
            TEMPORARY_UNAVAILABILITY,
            SERVICE_TERMINATION,
            CPU_CONTENTION,
            MEMORY_CONTENTION,
        )
    }
)
