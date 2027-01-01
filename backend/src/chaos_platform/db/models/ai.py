"""AI audit records.

Design section 11: the prompt and the structured response are persisted with
each run, AI is optional, and nothing it returns is trusted until the
deterministic validator has accepted it. ``outcome`` records that decision.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import JSON_DOCUMENT, Base, CreatedAtMixin, UuidPrimaryKeyMixin, enum_column
from ..enums import AiOutcome, AiPurpose
from .run import Run


class AiAuditRecord(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """One call to the model, with what was asked and what came back."""

    __tablename__ = "ai_audit_record"
    __table_args__ = (
        CheckConstraint("latency_ms >= 0", name="latency_not_negative"),
        CheckConstraint("input_tokens >= 0", name="input_tokens_not_negative"),
        CheckConstraint("output_tokens >= 0", name="output_tokens_not_negative"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("run.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[AiPurpose] = enum_column(AiPurpose, name="ai_purpose")
    outcome: Mapped[AiOutcome] = enum_column(AiOutcome, name="ai_outcome")
    model_id: Mapped[str] = mapped_column(String(128))
    prompt: Mapped[str] = mapped_column(Text)
    # Null when the call failed: the run still completes without it.
    response: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOCUMENT, default=None)
    rejection_reason: Mapped[str | None] = mapped_column(Text, default=None)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)

    run: Mapped[Run] = relationship(back_populates="ai_records")
