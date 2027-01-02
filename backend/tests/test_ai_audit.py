"""Every call leaves an audit row, whatever the boundary decided.

Design section 11: the prompt and the response are persisted with each run.
The acceptance adds that the rejection is logged with its reason and the
pinned model id is recorded on every call -- so "every call" includes the
ones that were refused and the ones that never came back.
"""

from __future__ import annotations

import uuid
from typing import Any, Mapping

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from chaos_platform.ai.audit import record_ai_call, run_ai_call
from chaos_platform.ai.client import AiClient
from chaos_platform.ai.transport import AiTimeoutError, TransportResponse
from chaos_platform.db.enums import AiOutcome, AiPurpose
from chaos_platform.db.models import AiAuditRecord
from sample_rows import build_graph
from test_ai_client import (
    CLEAN_ANALYSIS,
    COMMAND_BEARING_ANALYSIS,
    PINNED_MODEL,
    PROMPT,
    TIMEOUT_SECONDS,
    RecordingTransport,
    answering,
)

def client_with(transport: RecordingTransport) -> AiClient:
    return AiClient(
        transport=transport, model_id=PINNED_MODEL, timeout_seconds=TIMEOUT_SECONDS
    )


def rows_for(session: Session, run_id: uuid.UUID) -> list[AiAuditRecord]:
    session.flush()
    return list(
        session.scalars(
            select(AiAuditRecord).where(AiAuditRecord.run_id == run_id)
        ).all()
    )


def ids_for(session: Session, run_id: uuid.UUID) -> set[uuid.UUID]:
    """The audit rows a run already has, so a test can name only its own.

    The sample graph seeds one record, so counting rows would not identify
    which one a call just wrote.
    """
    return {row.id for row in rows_for(session, run_id)}


def only_new_row(
    session: Session, run_id: uuid.UUID, before: set[uuid.UUID]
) -> AiAuditRecord:
    new = [row for row in rows_for(session, run_id) if row.id not in before]
    assert len(new) == 1, "a call must leave exactly one audit row"
    return new[0]


def test_an_accepted_call_persists_its_prompt_response_and_pinned_model(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    before = ids_for(db_session, graph.run.id)

    # Act
    result = run_ai_call(
        db_session,
        client_with(answering(CLEAN_ANALYSIS)),
        run_id=graph.run.id,
        purpose=AiPurpose.RUN_ANALYSIS,
        prompt=PROMPT,
    )

    # Assert
    row = only_new_row(db_session, graph.run.id, before)
    assert result.outcome is AiOutcome.ACCEPTED
    assert row.outcome is AiOutcome.ACCEPTED
    assert row.model_id == PINNED_MODEL
    assert row.prompt == PROMPT
    assert row.response is not None
    assert row.rejection_reason is None
    assert row.input_tokens == 820
    assert row.output_tokens == 140


def test_a_rejected_call_persists_the_reason_and_the_body_that_caused_it(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    before = ids_for(db_session, graph.run.id)

    # Act
    result = run_ai_call(
        db_session,
        client_with(answering(COMMAND_BEARING_ANALYSIS)),
        run_id=graph.run.id,
        purpose=AiPurpose.RUN_ANALYSIS,
        prompt=PROMPT,
    )

    # Assert - the refused body is kept as evidence, and it is kept whole:
    # nothing was stripped out of it to make it acceptable.
    row = only_new_row(db_session, graph.run.id, before)
    assert row.outcome is AiOutcome.REJECTED
    assert row.rejection_reason == result.failure_reason
    assert "summary" in row.rejection_reason
    assert "docker restart" in str(row.response)
    assert row.model_id == PINNED_MODEL


def test_a_timed_out_call_persists_an_unavailable_row_with_no_response(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    before = ids_for(db_session, graph.run.id)
    transport = RecordingTransport(error=AiTimeoutError("timed out after 4.5s"))

    # Act
    result = run_ai_call(
        db_session,
        client_with(transport),
        run_id=graph.run.id,
        purpose=AiPurpose.RUN_ANALYSIS,
        prompt=PROMPT,
    )

    # Assert
    row = only_new_row(db_session, graph.run.id, before)
    assert result.outcome is AiOutcome.UNAVAILABLE
    assert row.outcome is AiOutcome.UNAVAILABLE
    assert row.response is None
    assert "timed out" in row.rejection_reason
    assert row.model_id == PINNED_MODEL


def test_the_run_still_has_its_other_rows_after_a_refused_call(
    db_session: Session,
) -> None:
    """The run completes without the analysis: a refusal is not a run failure."""
    # Arrange
    graph = build_graph(db_session)

    # Act
    run_ai_call(
        db_session,
        client_with(answering(COMMAND_BEARING_ANALYSIS)),
        run_id=graph.run.id,
        purpose=AiPurpose.RUN_ANALYSIS,
        prompt=PROMPT,
    )

    # Assert
    db_session.flush()
    assert db_session.get(type(graph.run), graph.run.id) is not None


def test_recording_a_result_for_an_unknown_run_is_refused(
    db_session: Session,
) -> None:
    # Arrange
    result = client_with(answering(CLEAN_ANALYSIS)).call(
        purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT
    )

    # Act / Assert - the foreign key is the guard; it must surface here rather
    # than at some later commit in unrelated code.
    with pytest.raises(IntegrityError):
        record_ai_call(db_session, run_id=uuid.uuid4(), result=result)
    db_session.rollback()


def _scripted(payload: Mapping[str, Any] | None) -> TransportResponse:
    return TransportResponse(
        payload=payload,
        body={"content": [{"type": "tool_use", "input": payload}]},
        input_tokens=1,
        output_tokens=1,
    )


def test_a_second_call_on_the_same_run_appends_rather_than_replaces(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    before = ids_for(db_session, graph.run.id)
    client = client_with(RecordingTransport(response=_scripted(CLEAN_ANALYSIS)))

    # Act
    run_ai_call(
        db_session,
        client,
        run_id=graph.run.id,
        purpose=AiPurpose.RUN_ANALYSIS,
        prompt=PROMPT,
    )
    run_ai_call(
        db_session,
        client,
        run_id=graph.run.id,
        purpose=AiPurpose.EXPERIMENT_PROPOSAL,
        prompt="Propose a follow-up experiment.",
    )

    # Assert - an audit log that overwrites is not an audit log.
    assert len(ids_for(db_session, graph.run.id) - before) == 2
