"""The injection ledger.

Design section 10 is explicit: each row records the **inverse** operation and
the pre-injection state, not only the forward one. Crash recovery restores a
target from this row alone, so both columns are mandatory. A forward
operation plus a guess at how to undo it is exactly the failure mode the
ledger exists to prevent.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import (
    JSON_DOCUMENT,
    Base,
    CreatedAtMixin,
    UuidPrimaryKeyMixin,
    enum_column,
)
from ..enums import InjectionState
from .experiment import Fault
from .run import Run, Stage


class InjectionLedgerEntry(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One applied fault and everything needed to take it back off."""

    __tablename__ = "injection_ledger_entry"
    __table_args__ = (
        # NOT NULL is not enough on its own: an inverse operation of JSON
        # ``null`` or a bare string satisfies it and still cannot be
        # replayed. Both columns must hold a JSON object.
        CheckConstraint(
            "jsonb_typeof(inverse_operation) = 'object'",
            name="inverse_operation_is_an_object",
        ),
        CheckConstraint(
            "jsonb_typeof(pre_injection_state) = 'object'",
            name="pre_injection_state_is_an_object",
        ),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("run.id", ondelete="CASCADE"), index=True
    )
    fault_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fault.id", ondelete="RESTRICT"), index=True
    )
    stage_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("stage.id", ondelete="SET NULL"), default=None, index=True
    )

    adapter: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(200), index=True)
    state: Mapped[InjectionState] = enum_column(
        InjectionState,
        name="injection_state",
        default=InjectionState.PENDING,
        index=True,
    )

    # What was applied.
    forward_operation: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)
    # How to take it back off, and what the target looked like beforehand.
    # Both are NOT NULL: a row that cannot be undone is not a ledger entry.
    inverse_operation: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)
    pre_injection_state: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)

    actor: Mapped[str] = mapped_column(String(128))
    injected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    restored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    restore_error: Mapped[str | None] = mapped_column(Text, default=None)

    run: Mapped[Run] = relationship(back_populates="injections")
    fault: Mapped[Fault] = relationship()
    stage: Mapped[Stage | None] = relationship()
