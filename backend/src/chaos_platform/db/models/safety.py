"""The single safety-event model (design section 9).

One model, one owner, two writers: the run orchestrator and the control
plane. Every entry names the actor responsible, and the table is append-only,
enforced in the database as well as in the append API.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..base import JSON_DOCUMENT, Base, CreatedAtMixin, UuidPrimaryKeyMixin, enum_column
from ..enums import SafetyEventKind, SafetyEventSeverity, SafetyEventSource

ACTOR_MAX_LENGTH = 128
SUMMARY_MAX_LENGTH = 500


class SafetyEvent(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One entry in the append-only safety-event log."""

    __tablename__ = "safety_event"
    __table_args__ = (
        # NOT NULL alone would accept "" or "   ", which records nobody.
        # The append API rejects those first; this is the backstop for any
        # writer that reaches the table another way.
        CheckConstraint("btrim(actor) <> ''", name="actor_not_blank"),
        CheckConstraint("btrim(summary) <> ''", name="summary_not_blank"),
    )

    # Null for control-plane audit entries that belong to no single run.
    # RESTRICT, not SET NULL: the table is append-only, so a cascade that
    # blanked run_id would be the database rewriting its own audit trail.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("run.id", ondelete="RESTRICT"), default=None, index=True
    )
    kind: Mapped[SafetyEventKind] = enum_column(
        SafetyEventKind, name="safety_event_kind", index=True
    )
    severity: Mapped[SafetyEventSeverity] = enum_column(
        SafetyEventSeverity, name="safety_event_severity"
    )
    source: Mapped[SafetyEventSource] = enum_column(
        SafetyEventSource, name="safety_event_source"
    )
    # NOT NULL by design: an unattributed control action is not auditable.
    actor: Mapped[str] = mapped_column(String(ACTOR_MAX_LENGTH))
    summary: Mapped[str] = mapped_column(String(SUMMARY_MAX_LENGTH))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    target: Mapped[str | None] = mapped_column(String(200), default=None)
    note: Mapped[str | None] = mapped_column(Text, default=None)
