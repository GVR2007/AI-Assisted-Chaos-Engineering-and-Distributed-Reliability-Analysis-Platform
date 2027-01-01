"""One row of every model, persisted and reloaded from a real Postgres."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from chaos_platform.db.enums import (
    AiOutcome,
    FaultKind,
    InjectionState,
    LeaseState,
    RunStatus,
    SafetyEventKind,
    StageKind,
    TelemetryBackend,
)
from chaos_platform.db.models import (
    AiAuditRecord,
    Experiment,
    Fault,
    Hypothesis,
    InjectionLedgerEntry,
    PolicySnapshot,
    Run,
    SafetyEvent,
    Stage,
    TargetLease,
    TelemetryReference,
)
from sample_rows import (
    ACTOR,
    DEFAULT_TARGET,
    INVERSE_OPERATION,
    PRE_INJECTION_STATE,
    build_graph,
)

MODEL_COUNT = 11


@contextmanager
def _reader(session: Session) -> Iterator[Session]:
    """Open a second session on the same connection, holding no loaded rows."""
    reader = Session(
        bind=session.get_bind(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield reader
    finally:
        reader.close()


def _reload(session: Session, graph_row: object) -> object:
    """Fetch ``graph_row`` again through a session that never held it."""
    with _reader(session) as reader:
        return reader.get(type(graph_row), graph_row.id)


def test_every_model_persists_and_reloads(db_session: Session) -> None:
    # Arrange
    graph = build_graph(db_session)
    rows = graph.as_mapping()
    db_session.commit()
    db_session.expunge_all()

    # Act
    reloaded = {name: _reload(db_session, row) for name, row in rows.items()}

    # Assert: every model is covered, and every row came back.
    assert len(reloaded) == MODEL_COUNT
    assert all(row is not None for row in reloaded.values())
    assert {type(row) for row in reloaded.values()} == {
        AiAuditRecord, Experiment, Fault, Hypothesis, InjectionLedgerEntry,
        PolicySnapshot, Run, SafetyEvent, Stage, TargetLease, TelemetryReference,
    }


def test_reloaded_rows_keep_their_enum_json_and_timestamp_values(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.commit()
    db_session.expunge_all()

    # Act
    experiment = _reload(db_session, graph.experiment)
    fault = _reload(db_session, graph.fault)
    run = _reload(db_session, graph.run)
    stage = _reload(db_session, graph.stage)
    telemetry = _reload(db_session, graph.telemetry)

    # Assert
    assert experiment.name == graph.experiment.name
    assert fault.kind is FaultKind.CPU_CONTENTION
    assert fault.parameters == {"quota_remaining_percent": 25}
    assert run.status is RunStatus.RUNNING
    assert run.image_digests == graph.run.image_digests
    assert stage.kind is StageKind.FAULT
    assert telemetry.backend is TelemetryBackend.PROMETHEUS
    assert telemetry.sample == graph.telemetry.sample
    assert telemetry.window_start == datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def test_reloaded_ledger_entry_carries_the_inverse_operation(
    db_session: Session,
) -> None:
    # Design section 10: crash recovery depends on this row alone.
    # Arrange
    graph = build_graph(db_session)
    db_session.commit()
    db_session.expunge_all()

    # Act
    entry = _reload(db_session, graph.injection)

    # Assert
    assert entry.state is InjectionState.INJECTED
    assert entry.inverse_operation == INVERSE_OPERATION
    assert entry.pre_injection_state == PRE_INJECTION_STATE
    assert entry.inverse_operation != entry.forward_operation


def test_reloaded_safety_event_and_lease_keep_their_actor(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.commit()
    db_session.expunge_all()

    # Act
    event = _reload(db_session, graph.safety_event)
    lease = _reload(db_session, graph.lease)
    ai_record = _reload(db_session, graph.ai_record)

    # Assert
    assert event.actor == ACTOR
    assert event.kind is SafetyEventKind.LEASE_ACQUIRED
    assert lease.state is LeaseState.ACTIVE
    assert lease.target == DEFAULT_TARGET
    assert lease.holder == ACTOR
    assert ai_record.outcome is AiOutcome.ACCEPTED


def test_relationships_navigate_from_the_run(db_session: Session) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.commit()
    db_session.expunge_all()

    # Act / Assert
    with _reader(db_session) as reader:
        run = reader.get(Run, graph.run.id)
        assert [stage.id for stage in run.stages] == [graph.stage.id]
        assert [entry.id for entry in run.injections] == [graph.injection.id]
        assert [ref.id for ref in run.telemetry_references] == [graph.telemetry.id]
        assert [record.id for record in run.ai_records] == [graph.ai_record.id]
        assert run.experiment.hypotheses[0].id == graph.hypothesis.id
        assert run.policy_snapshot.document["max_severity"] == 3
