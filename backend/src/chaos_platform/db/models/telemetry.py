"""Telemetry references with their evidence materialised.

Design section 10: every stage stores the sampled series and trace or log
excerpts alongside the query, so a report stays readable after Prometheus,
Tempo or Loki retention lapses.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import JSON_DOCUMENT, Base, CreatedAtMixin, UuidPrimaryKeyMixin, enum_column
from ..enums import TelemetryBackend, TelemetryKind
from .run import Run, Stage


class TelemetryReference(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One query against a telemetry backend, plus the sample it returned."""

    __tablename__ = "telemetry_reference"
    __table_args__ = (
        CheckConstraint("window_end >= window_start", name="window_ordered"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("run.id", ondelete="CASCADE"), index=True
    )
    stage_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("stage.id", ondelete="CASCADE"), default=None, index=True
    )
    kind: Mapped[TelemetryKind] = enum_column(TelemetryKind, name="telemetry_kind")
    backend: Mapped[TelemetryBackend] = enum_column(
        TelemetryBackend, name="telemetry_backend"
    )
    service: Mapped[str | None] = mapped_column(String(200), default=None, index=True)
    query: Mapped[str] = mapped_column(Text)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The materialised evidence, so the report outlives backend retention.
    sample: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)
    retention_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    run: Mapped[Run] = relationship(back_populates="telemetry_references")
    stage: Mapped[Stage | None] = relationship()
