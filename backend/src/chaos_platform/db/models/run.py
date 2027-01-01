"""A single execution of an experiment, and the stages it moves through."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import (
    JSON_DOCUMENT,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UuidPrimaryKeyMixin,
    enum_column,
)
from ..enums import RunStatus, StageKind, StageStatus, Verdict
from .experiment import MIN_STAGE_SECONDS, Experiment
from .policy import PolicySnapshot

if TYPE_CHECKING:  # pragma: no cover
    from .ai import AiAuditRecord
    from .ledger import InjectionLedgerEntry
    from .telemetry import TelemetryReference

# Design section 8: every stage waits 30s after its boundary before querying.
DEFAULT_SETTLE_DELAY_SECONDS = 30


class Run(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One execution, pinned to the conditions it ran under."""

    __tablename__ = "run"

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment.id", ondelete="RESTRICT"), index=True
    )
    policy_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("policy_snapshot.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[RunStatus] = enum_column(
        RunStatus, name="run_status", default=RunStatus.PENDING, index=True
    )
    verdict: Mapped[Verdict | None] = enum_column(
        Verdict, name="run_verdict", default=None, nullable=True
    )
    requested_by: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    abort_reason: Mapped[str | None] = mapped_column(Text, default=None)

    # Reproducibility pins, design section 10.
    load_profile: Mapped[str] = mapped_column(String(64))
    generator_version: Mapped[str] = mapped_column(String(64))
    image_digests: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    ai_model_id: Mapped[str | None] = mapped_column(String(128), default=None)

    experiment: Mapped[Experiment] = relationship(back_populates="runs")
    policy_snapshot: Mapped[PolicySnapshot] = relationship()
    stages: Mapped[list["Stage"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="Stage.sequence"
    )
    injections: Mapped[list["InjectionLedgerEntry"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    telemetry_references: Mapped[list["TelemetryReference"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    ai_records: Mapped[list["AiAuditRecord"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class Stage(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One stage of a run, with the timeline the evidence is attached to."""

    __tablename__ = "stage"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_stage_run_id_sequence"),
        CheckConstraint(
            f"planned_duration_seconds >= {MIN_STAGE_SECONDS}",
            name="planned_duration_at_least_minimum",
        ),
        CheckConstraint("settle_delay_seconds >= 0", name="settle_delay_not_negative"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("run.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[StageKind] = enum_column(StageKind, name="stage_kind")
    sequence: Mapped[int] = mapped_column(Integer)
    status: Mapped[StageStatus] = enum_column(
        StageStatus, name="stage_status", default=StageStatus.PENDING
    )
    planned_duration_seconds: Mapped[int] = mapped_column(Integer)
    settle_delay_seconds: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_SETTLE_DELAY_SECONDS
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    run: Mapped[Run] = relationship(back_populates="stages")
