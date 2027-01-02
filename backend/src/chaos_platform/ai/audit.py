"""Persistence of what was asked, what came back, and what was decided.

Design section 11: the prompt and the response are persisted with each run
for audit. The acceptance adds that the rejection is logged with its reason
and the pinned model id is recorded on every call -- so a refused call and a
timed-out call leave a row too. An audit log that only records successes
cannot answer the question it exists for.

:func:`run_ai_call` is the wired entry point: it calls and records in one
step, so no code path can take the answer without leaving the trail.
:class:`chaos_platform.ai.client.AiClient` is deliberately free of the
session, which keeps the boundary testable without a database.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from ..db.enums import AiPurpose
from ..db.models import AiAuditRecord
from .client import AiCallResult, AiClient


def record_ai_call(
    session: Session, *, run_id: uuid.UUID, result: AiCallResult
) -> AiAuditRecord:
    """Append one audit row for ``result`` and return it.

    The row is flushed, so a bad run id surfaces here rather than at some
    later commit in unrelated code. The response is stored exactly as it
    arrived, including a refused one: the record is evidence, and evidence
    that has been tidied is not evidence.
    """
    record = AiAuditRecord(
        run_id=run_id,
        purpose=result.purpose,
        outcome=result.outcome,
        model_id=result.model_id,
        prompt=result.prompt,
        response=None if result.raw_response is None else dict(result.raw_response),
        # Stored whole. The column is unbounded text, and the reason is
        # already short by construction: the text guard quotes a bounded
        # excerpt and the schema explainer reports a bounded number of
        # problems. Truncating here would lose the one part of the row an
        # operator reads.
        rejection_reason=result.failure_reason,
        latency_ms=result.latency_ms,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
    )
    session.add(record)
    session.flush()
    return record


def run_ai_call(
    session: Session,
    client: AiClient,
    *,
    run_id: uuid.UUID,
    purpose: AiPurpose,
    prompt: str,
) -> AiCallResult:
    """Call the model for ``run_id`` and record the call, whatever it decided."""
    result = client.call(purpose=purpose, prompt=prompt)
    record_ai_call(session, run_id=run_id, result=result)
    return result
