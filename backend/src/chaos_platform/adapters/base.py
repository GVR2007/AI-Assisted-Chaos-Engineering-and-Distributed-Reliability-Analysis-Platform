"""What every fault adapter must provide, including how to undo itself.

An adapter that can cause a fault but not reverse it leaves the platform
holding a change nobody can account for. So an injection is not a bare
side effect: it returns an :class:`Injection` carrying the inverse operation
and the state needed to perform it, which is what the ledger's ``ORPHANED``
state and "the inverse operation recorded on the same row" exist for.

Adapters never decide *whether* a fault is permitted. The allowlist
(:mod:`chaos_platform.faults`) decides what may run and with what
parameters, and :mod:`chaos_platform.targets` decides what may be touched.
An adapter that carried its own opinion on either would be a second copy of
a rule -- the defect filed as #18.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..db.enums import FaultKind


class AdapterError(RuntimeError):
    """An adapter could not do what was asked."""


class UnsupportedFaultError(AdapterError):
    """This adapter does not implement that fault kind."""


class InjectionFailed(AdapterError):
    """The fault could not be put in place. Nothing was changed."""


class RestoreFailed(AdapterError):
    """The fault could not be undone. Something *is* still changed."""


@dataclass(frozen=True, slots=True)
class Injection:
    """A fault that is in place, and everything needed to undo it.

    ``restore_state`` holds what the adapter read *before* changing anything
    -- the original restart policy, the original CPU quota -- so a restore
    puts back what was actually there rather than what the default happens to
    be today.
    """

    kind: FaultKind
    target: str
    parameters: Mapping[str, Any]
    #: Human-readable inverse, recorded on the ledger row beside the state.
    restore_operation: str
    restore_state: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.target.strip():
            raise InjectionFailed("an injection must name its target")
        if not self.restore_operation.strip():
            raise InjectionFailed(
                f"{self.kind.value} must declare how it is undone"
            )


@runtime_checkable
class FaultAdapter(Protocol):
    """The interface the orchestrator drives."""

    @property
    def supported_kinds(self) -> frozenset[FaultKind]:
        """The fault kinds this adapter implements."""
        ...

    def inject(
        self, target: str, kind: FaultKind, parameters: Mapping[str, Any]
    ) -> Injection:
        """Put the fault in place and return how to undo it."""
        ...

    def restore(self, injection: Injection) -> None:
        """Undo one injection. Must be safe to call twice."""
        ...
