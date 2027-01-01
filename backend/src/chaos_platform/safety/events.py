"""The append-only safety-event API (design section 9).

This module is the only supported way to write a safety event. Tasks 19 and
44 are its only callers: 19 for run-scoped safety decisions, 44 for
control-plane audit entries.

Every entry names an actor. The column is NOT NULL and the database refuses
updates and deletes, but neither catches an actor of ``""`` or ``"   "``,
which would satisfy the constraint while recording nobody. That check lives
here, ahead of the flush.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from ..db.enums import SafetyEventKind, SafetyEventSeverity, SafetyEventSource
from ..db.models.safety import ACTOR_MAX_LENGTH, SUMMARY_MAX_LENGTH, SafetyEvent


class SafetyEventError(ValueError):
    """A safety event was rejected before it reached the log."""


class MissingActorError(SafetyEventError):
    """No actor was named, so the entry would not be auditable."""


class MissingSummaryError(SafetyEventError):
    """No summary was given, so the entry would not be readable."""


def _require_text(
    value: str | None, *, field: str, limit: int, error: type[SafetyEventError]
) -> str:
    """Return ``value`` stripped, or raise when it is absent or oversized."""
    stripped = (value or "").strip()
    if not stripped:
        raise error(f"a safety event requires a non-empty {field}")
    if len(stripped) > limit:
        raise SafetyEventError(
            f"{field} is {len(stripped)} characters, limit is {limit}"
        )
    return stripped


def normalise_actor(actor: str | None) -> str:
    """Return the actor to record, rejecting an absent or blank one."""
    return _require_text(
        actor, field="actor", limit=ACTOR_MAX_LENGTH, error=MissingActorError
    )


def append_safety_event(
    session: Session,
    *,
    kind: SafetyEventKind,
    severity: SafetyEventSeverity,
    source: SafetyEventSource,
    actor: str | None,
    summary: str,
    run_id: uuid.UUID | None = None,
    target: str | None = None,
    detail: Mapping[str, Any] | None = None,
    note: str | None = None,
) -> SafetyEvent:
    """Append one entry to the safety-event log and return it.

    The entry is flushed, so a constraint violation surfaces here rather than
    at some later commit. ``detail`` is copied, so a later edit of the
    caller's mapping cannot reach the stored row.
    """
    event = SafetyEvent(
        run_id=run_id,
        kind=kind,
        severity=severity,
        source=source,
        actor=normalise_actor(actor),
        summary=_require_text(
            summary,
            field="summary",
            limit=SUMMARY_MAX_LENGTH,
            error=MissingSummaryError,
        ),
        target=target,
        detail=dict(detail or {}),
        note=note,
    )
    session.add(event)
    session.flush()
    return event
