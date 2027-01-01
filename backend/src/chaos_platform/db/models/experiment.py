"""The experiment definition: what to break, and what should stay true."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import (
    JSON_DOCUMENT,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UuidPrimaryKeyMixin,
    enum_column,
)
from ..enums import (
    ComparisonOperator,
    ExperimentStatus,
    FaultKind,
    HypothesisMetric,
)

if TYPE_CHECKING:  # pragma: no cover
    from .run import Run

# Design section 8 fixes the severity scale at 1-5 and forbids any stage
# shorter than 60 seconds.
MIN_SEVERITY = 1
MAX_SEVERITY = 5
MIN_STAGE_SECONDS = 60


class Experiment(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A reusable experiment specification."""

    __tablename__ = "experiment"

    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    environment: Mapped[str] = mapped_column(String(64))
    status: Mapped[ExperimentStatus] = enum_column(
        ExperimentStatus, name="experiment_status", default=ExperimentStatus.DRAFT
    )
    created_by: Mapped[str] = mapped_column(String(128))

    hypotheses: Mapped[list["Hypothesis"]] = relationship(
        back_populates="experiment", cascade="all, delete-orphan"
    )
    faults: Mapped[list["Fault"]] = relationship(
        back_populates="experiment", cascade="all, delete-orphan"
    )
    runs: Mapped[list["Run"]] = relationship(back_populates="experiment")


class Hypothesis(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One measurable reliability assertion belonging to an experiment."""

    __tablename__ = "hypothesis"
    __table_args__ = (
        CheckConstraint("window_seconds > 0", name="window_seconds_positive"),
    )

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment.id", ondelete="CASCADE"), index=True
    )
    statement: Mapped[str] = mapped_column(Text)
    metric: Mapped[HypothesisMetric] = enum_column(
        HypothesisMetric, name="hypothesis_metric"
    )
    comparison: Mapped[ComparisonOperator] = enum_column(
        ComparisonOperator, name="comparison_operator"
    )
    threshold: Mapped[float] = mapped_column(Float)
    # Null means the assertion is about the system as a whole.
    target_service: Mapped[str | None] = mapped_column(String(200), default=None)
    window_seconds: Mapped[int] = mapped_column(Integer)

    experiment: Mapped[Experiment] = relationship(back_populates="hypotheses")


class Fault(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One fault operation an experiment is allowed to apply."""

    __tablename__ = "fault"
    __table_args__ = (
        CheckConstraint(
            f"severity BETWEEN {MIN_SEVERITY} AND {MAX_SEVERITY}",
            name="severity_in_range",
        ),
        CheckConstraint(
            f"duration_seconds >= {MIN_STAGE_SECONDS}", name="duration_at_least_minimum"
        ),
    )

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[FaultKind] = enum_column(FaultKind, name="fault_kind")
    target: Mapped[str] = mapped_column(String(200), index=True)
    severity: Mapped[int] = mapped_column(Integer)
    duration_seconds: Mapped[int] = mapped_column(Integer)
    # Adapter-specific scope, for example the Toxiproxy listener to degrade.
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)

    experiment: Mapped[Experiment] = relationship(back_populates="faults")
