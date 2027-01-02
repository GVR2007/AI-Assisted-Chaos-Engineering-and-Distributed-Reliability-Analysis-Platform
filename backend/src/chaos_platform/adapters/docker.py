"""The Docker adapter: service termination and temporary unavailability.

Every call goes through the socket proxy, so the operations available here
are exactly the ten on its allowlist -- this adapter cannot create a
container or exec into one even if it tried, because the proxy would refuse
before the request reached the socket.

The two faults and their inverses:

====================================  ===========================  ==========================
fault                                 what it does                 how it is undone
====================================  ===========================  ==========================
``service_termination`` sev 3         SIGTERM, restart intact      the supervisor restarts it
``service_termination`` sev 5         restart suspended, SIGKILL   restart policy put back,
                                                                   then start
``temporary_unavailability``          pause, on a duty cycle       unpause
====================================  ===========================  ==========================

Severity 5 sets the restart policy to ``no`` *before* signalling, because a
supervisor that restarts the container between the signal and the policy
change would make "restart suspended for the fault duration" untrue. The
original policy is read first and carried in the injection, so the restore
puts back what was actually configured rather than today's default.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any, Final

from ..control.docker_proxy import DockerOperationRefused, DockerSocketProxy
from ..db.enums import FaultKind
from ..faults import validate_parameters
from ..faults.catalog import (
    PAUSE_DUTY_CYCLE_PERCENT,
    RESTART_POLICY,
    RESTART_SUSPENDED,
    SIGNAL,
)
from ..targets import require_demo_container
from .base import (
    FaultAdapter,
    Injection,
    InjectionFailed,
    RestoreFailed,
    UnsupportedFaultError,
)

LOGGER: Final = logging.getLogger(__name__)

SUPPORTED_KINDS: Final[frozenset[FaultKind]] = frozenset(
    {FaultKind.SERVICE_TERMINATION, FaultKind.TEMPORARY_UNAVAILABILITY}
)

#: Docker's name for "do not restart this container".
RESTART_POLICY_NONE: Final = "no"
#: The key the restore state keeps the original policy under.
ORIGINAL_RESTART_POLICY: Final = "original_restart_policy"

#: One duty-cycle period. A 25% duty cycle means paused for the first quarter
#: of each period. Short enough that a 120s fault stage contains several
#: periods, long enough that the pause is visible in a 5s scrape.
DUTY_CYCLE_PERIOD_SECONDS: Final = 20.0
FULL_DUTY_CYCLE_PERCENT: Final = 100

RESTORE_BY_SUPERVISOR: Final = "the supervisor restarts the container"
RESTORE_POLICY_AND_START: Final = "restore the restart policy, then start the container"
RESTORE_UNPAUSE: Final = "unpause the container"


def should_be_paused(duty_cycle_percent: int, elapsed_seconds: float) -> bool:
    """Whether a duty-cycled pause should be in effect at ``elapsed_seconds``.

    A pure function, so every boundary is testable without waiting. The
    adapter owns the mechanism and the schedule; the orchestrator owns the
    clock and calls :func:`DockerAdapter.apply_schedule` as it ticks. A
    background thread here would make the fault's timing invisible to the
    run that is supposed to be measuring it.
    """
    if duty_cycle_percent >= FULL_DUTY_CYCLE_PERCENT:
        return True
    position = elapsed_seconds % DUTY_CYCLE_PERIOD_SECONDS
    paused_for = DUTY_CYCLE_PERIOD_SECONDS * duty_cycle_percent / 100
    return position < paused_for


class DockerAdapter(FaultAdapter):
    """Injects and restores Docker faults through the socket proxy."""

    def __init__(self, proxy: DockerSocketProxy) -> None:
        self._proxy = proxy

    @property
    def supported_kinds(self) -> frozenset[FaultKind]:
        return SUPPORTED_KINDS

    # -- injection ------------------------------------------------------

    def inject(
        self, target: str, kind: FaultKind, parameters: Mapping[str, Any]
    ) -> Injection:
        """Put one fault in place.

        The target and the parameters are checked against the shared
        allowlists before anything is sent, so a refusal costs no change.
        """
        if kind not in SUPPORTED_KINDS:
            raise UnsupportedFaultError(
                f"the Docker adapter implements"
                f" {', '.join(sorted(one.value for one in SUPPORTED_KINDS))},"
                f" not {kind.value}"
            )
        # Raises TargetError for an unknown target, and PlatformTargetRefused
        # for one of the platform's own containers. Not caught: the caller
        # needs to tell a typo from an attempt on the platform.
        container = require_demo_container(target)
        checked = validate_parameters(kind, parameters)

        if kind is FaultKind.SERVICE_TERMINATION:
            return self._terminate(container, checked)
        return self._pause(container, checked)

    def _terminate(self, container: str, parameters: dict[str, Any]) -> Injection:
        suspend = parameters[RESTART_POLICY] == RESTART_SUSPENDED
        original = self._read_restart_policy(container)

        if suspend:
            # Before the signal: a supervisor that restarted the container in
            # between would make "restart suspended" untrue for the window
            # that matters.
            self._set_restart_policy(container, RESTART_POLICY_NONE)

        signal = parameters[SIGNAL]
        try:
            self._proxy.request("POST", f"/containers/{container}/kill?signal={signal}")
        except DockerOperationRefused:
            raise
        except Exception as error:  # noqa: BLE001 - transport errors vary
            if suspend:
                # Put the policy back: the fault did not happen, so the
                # change that was only there to support it must not persist.
                self._set_restart_policy(container, original)
            raise InjectionFailed(
                f"could not signal {container} with {signal}: {error}"
            ) from error

        LOGGER.info("sent %s to %s", signal, container)
        return Injection(
            kind=FaultKind.SERVICE_TERMINATION,
            target=container,
            parameters=dict(parameters),
            restore_operation=(
                RESTORE_POLICY_AND_START if suspend else RESTORE_BY_SUPERVISOR
            ),
            restore_state={ORIGINAL_RESTART_POLICY: original},
        )

    def _pause(self, container: str, parameters: dict[str, Any]) -> Injection:
        try:
            self._proxy.request("POST", f"/containers/{container}/pause")
        except DockerOperationRefused:
            raise
        except Exception as error:  # noqa: BLE001 - transport errors vary
            raise InjectionFailed(f"could not pause {container}: {error}") from error

        LOGGER.info(
            "paused %s at %s%% duty cycle",
            container,
            parameters[PAUSE_DUTY_CYCLE_PERCENT],
        )
        return Injection(
            kind=FaultKind.TEMPORARY_UNAVAILABILITY,
            target=container,
            parameters=dict(parameters),
            restore_operation=RESTORE_UNPAUSE,
        )

    # -- the duty cycle -------------------------------------------------

    def apply_schedule(self, injection: Injection, elapsed_seconds: float) -> bool:
        """Pause or unpause to match the duty cycle. Returns "is paused now".

        Called by the orchestrator as it ticks. Idempotent per state: Docker
        refuses to pause a paused container, so the current state is read
        first rather than assumed.
        """
        if injection.kind is not FaultKind.TEMPORARY_UNAVAILABILITY:
            raise UnsupportedFaultError(
                f"{injection.kind.value} has no duty cycle"
            )
        wanted = should_be_paused(
            int(injection.parameters[PAUSE_DUTY_CYCLE_PERCENT]), elapsed_seconds
        )
        if wanted == self._is_paused(injection.target):
            return wanted
        operation = "pause" if wanted else "unpause"
        self._proxy.request("POST", f"/containers/{injection.target}/{operation}")
        return wanted

    # -- restore --------------------------------------------------------

    def restore(self, injection: Injection) -> None:
        """Undo one injection. Safe to call twice."""
        if injection.kind is FaultKind.SERVICE_TERMINATION:
            self._restore_termination(injection)
            return
        if injection.kind is FaultKind.TEMPORARY_UNAVAILABILITY:
            self._restore_pause(injection)
            return
        raise UnsupportedFaultError(
            f"the Docker adapter cannot restore {injection.kind.value}"
        )

    def _restore_termination(self, injection: Injection) -> None:
        original = str(
            injection.restore_state.get(ORIGINAL_RESTART_POLICY, "")
        )
        try:
            if original and original != RESTART_POLICY_NONE:
                self._set_restart_policy(injection.target, original)
            if not self._is_running(injection.target):
                self._proxy.request("POST", f"/containers/{injection.target}/start")
        except Exception as error:  # noqa: BLE001 - transport errors vary
            raise RestoreFailed(
                f"could not restore {injection.target}: {error}"
            ) from error

    def _restore_pause(self, injection: Injection) -> None:
        try:
            if self._is_paused(injection.target):
                self._proxy.request("POST", f"/containers/{injection.target}/unpause")
        except Exception as error:  # noqa: BLE001 - transport errors vary
            raise RestoreFailed(
                f"could not unpause {injection.target}: {error}"
            ) from error

    # -- reading the container ------------------------------------------

    def _inspect(self, container: str) -> dict[str, Any]:
        answer = self._proxy.request("GET", f"/containers/{container}/json")
        return answer if isinstance(answer, dict) else {}

    def _read_restart_policy(self, container: str) -> str:
        """The container's configured restart policy, before it is changed."""
        host_config = self._inspect(container).get("HostConfig") or {}
        policy = host_config.get("RestartPolicy") or {}
        return str(policy.get("Name") or RESTART_POLICY_NONE)

    def _set_restart_policy(self, container: str, name: str) -> None:
        body = json.dumps({"RestartPolicy": {"Name": name}}).encode()
        self._proxy.request("POST", f"/containers/{container}/update", body)

    def _state(self, container: str) -> dict[str, Any]:
        return self._inspect(container).get("State") or {}

    def _is_paused(self, container: str) -> bool:
        return bool(self._state(container).get("Paused"))

    def _is_running(self, container: str) -> bool:
        return bool(self._state(container).get("Running"))
