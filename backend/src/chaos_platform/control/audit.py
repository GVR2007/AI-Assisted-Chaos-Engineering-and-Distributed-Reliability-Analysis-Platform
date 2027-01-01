"""Writing control actions to the append-only safety-event log.

Design section 9 gives the safety-event model two writers; this is the
control-plane one. Every accepted control action is recorded with the actor
that performed it, because an append-only log whose entries cannot be
attributed answers "what happened" but not "who did it".

The audit entry is written **in the same transaction as the action**. A
separate commit would let an action succeed with no record of it, which is
the failure mode the log exists to prevent.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

from ..db.enums import SafetyEventKind, SafetyEventSeverity, SafetyEventSource
from ..db.models.safety import SafetyEvent
from ..safety.events import append_safety_event
from .auth import Principal

LOGGER: Final = logging.getLogger(__name__)

#: Control actions severe enough to read as more than routine.
CRITICAL_ACTIONS: Final[frozenset[str]] = frozenset({"emergency_stop"})


def record_control_action(
    session: Session,
    *,
    principal: Principal,
    action: str,
    summary: str,
    target: str | None = None,
    run_id: UUID | None = None,
    detail: Mapping[str, Any] | None = None,
) -> SafetyEvent:
    """Append one control action to the safety-event log.

    The actor comes from the authenticated principal, never from the request
    body: a caller must not be able to name somebody else as the actor.
    """
    severity = (
        SafetyEventSeverity.CRITICAL
        if action in CRITICAL_ACTIONS
        else SafetyEventSeverity.INFO
    )
    entry = append_safety_event(
        session,
        kind=SafetyEventKind.CONTROL_ACTION,
        severity=severity,
        source=SafetyEventSource.CONTROL_PLANE,
        actor=principal.actor,
        summary=summary,
        run_id=run_id,
        target=target,
        detail={"action": action, **dict(detail or {})},
    )
    LOGGER.info("control action %s by %s", action, principal.actor)
    return entry
