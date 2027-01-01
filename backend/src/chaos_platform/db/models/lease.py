"""Per-target leases: one active experiment per target (design section 9).

The rule is a partial unique index rather than application logic, so two
concurrent submissions cannot both pass a check-then-insert and interleave
their restores. A refused submission is refused, never queued.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import Base, CreatedAtMixin, UuidPrimaryKeyMixin, enum_column
from ..enums import LeaseState
from .experiment import Experiment
from .run import Run

ACTIVE_LEASE_INDEX = "uq_target_lease_active_target"


class TargetLease(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """An exclusive claim on one fault target for the duration of a run."""

    __tablename__ = "target_lease"
    __table_args__ = (
        # Partial, so released leases accumulate as history without blocking
        # the next run on the same target.
        Index(
            ACTIVE_LEASE_INDEX,
            "target",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    target: Mapped[str] = mapped_column(String(200))
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("run.id", ondelete="CASCADE"), index=True
    )
    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment.id", ondelete="CASCADE"), index=True
    )
    state: Mapped[LeaseState] = enum_column(
        LeaseState, name="lease_state", default=LeaseState.ACTIVE
    )
    holder: Mapped[str] = mapped_column(String(128))
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Null means the lease is still held; the partial unique index keys on it.
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    run: Mapped[Run] = relationship()
    experiment: Mapped[Experiment] = relationship()
