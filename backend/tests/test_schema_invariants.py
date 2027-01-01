"""Constraints the schema must enforce itself, not merely expect of callers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from chaos_platform.db.enums import InjectionState, LeaseState
from chaos_platform.db.models import (
    Fault,
    InjectionLedgerEntry,
    Stage,
    TargetLease,
)
from sample_rows import (
    DEFAULT_TARGET,
    FAULT_DURATION_SECONDS,
    build_additional_run,
    build_graph,
)

LATER = datetime(2027, 1, 1, 13, 0, tzinfo=UTC)


def _expect_integrity_error(session: Session) -> None:
    """Flush, requiring a constraint violation, then return to a usable state."""
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_a_second_active_lease_on_one_target_is_refused(
    db_session: Session,
) -> None:
    # Design section 9: one active experiment per target, enforced in the
    # database so two submissions cannot both pass a check-then-insert.
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        TargetLease(
            target=DEFAULT_TARGET,
            run=graph.run,
            experiment=graph.experiment,
            state=LeaseState.ACTIVE,
            holder="second-operator",
            acquired_at=LATER,
            expires_at=LATER + timedelta(seconds=FAULT_DURATION_SECONDS),
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


def test_a_released_lease_frees_the_target(db_session: Session) -> None:
    # Arrange
    graph = build_graph(db_session)
    graph.lease.released_at = LATER
    graph.lease.state = LeaseState.RELEASED
    db_session.flush()

    # Act
    db_session.add(
        TargetLease(
            target=DEFAULT_TARGET,
            run=graph.run,
            experiment=graph.experiment,
            state=LeaseState.ACTIVE,
            holder="second-operator",
            acquired_at=LATER,
            expires_at=LATER + timedelta(seconds=FAULT_DURATION_SECONDS),
        )
    )
    db_session.flush()

    # Assert
    active = db_session.execute(
        select(func.count())
        .select_from(TargetLease)
        .where(TargetLease.target == DEFAULT_TARGET)
        .where(TargetLease.released_at.is_(None))
    ).scalar_one()
    assert active == 1


def test_a_ledger_entry_without_an_inverse_operation_is_refused(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        InjectionLedgerEntry(
            run=graph.run,
            fault=graph.fault,
            adapter="docker",
            target=DEFAULT_TARGET,
            state=InjectionState.PENDING,
            forward_operation={"operation": "pause"},
            inverse_operation=None,
            pre_injection_state={"paused": False},
            actor="operator",
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


def test_a_ledger_entry_without_pre_injection_state_is_refused(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        InjectionLedgerEntry(
            run=graph.run,
            fault=graph.fault,
            adapter="docker",
            target=DEFAULT_TARGET,
            state=InjectionState.PENDING,
            forward_operation={"operation": "pause"},
            inverse_operation={"operation": "unpause"},
            pre_injection_state=None,
            actor="operator",
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


@pytest.mark.parametrize("severity", [0, 6])
def test_severity_outside_the_one_to_five_scale_is_refused(
    db_session: Session, severity: int
) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        Fault(
            experiment=graph.experiment,
            kind=graph.fault.kind,
            target="demo-payments",
            severity=severity,
            duration_seconds=FAULT_DURATION_SECONDS,
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


def test_a_fault_shorter_than_the_minimum_stage_is_refused(
    db_session: Session,
) -> None:
    # Design section 8: no stage may be shorter than 60 seconds.
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        Fault(
            experiment=graph.experiment,
            kind=graph.fault.kind,
            target="demo-payments",
            severity=2,
            duration_seconds=30,
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


def test_two_stages_cannot_share_a_sequence_number(db_session: Session) -> None:
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        Stage(
            run=graph.run,
            kind=graph.stage.kind,
            sequence=graph.stage.sequence,
            planned_duration_seconds=FAULT_DURATION_SECONDS,
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)


def test_deleting_a_run_removes_its_stages_and_ledger_entries(
    db_session: Session,
) -> None:
    # Arrange
    graph = build_graph(db_session)
    run = build_additional_run(db_session, graph)
    run_id = run.id

    # Act
    db_session.delete(run)
    db_session.flush()

    # Assert
    remaining_stages = db_session.execute(
        select(func.count()).select_from(Stage).where(Stage.run_id == run_id)
    ).scalar_one()
    remaining_entries = db_session.execute(
        select(func.count())
        .select_from(InjectionLedgerEntry)
        .where(InjectionLedgerEntry.run_id == run_id)
    ).scalar_one()
    assert (remaining_stages, remaining_entries) == (0, 0)


def test_a_run_with_safety_events_cannot_be_deleted(db_session: Session) -> None:
    # The safety-event log is append-only, so deleting a run it refers to
    # would mean the database quietly editing its own audit trail.
    # Arrange
    graph = build_graph(db_session)

    # Act
    db_session.delete(graph.run)

    # Assert
    _expect_integrity_error(db_session)


@pytest.mark.parametrize(
    "inverse", [None, "unpause", ["unpause"]], ids=["null", "string", "array"]
)
def test_a_ledger_entry_whose_inverse_is_not_an_object_is_refused(
    db_session: Session, inverse: object
) -> None:
    # NOT NULL alone accepts JSON null, which cannot be replayed either.
    # Arrange
    graph = build_graph(db_session)
    db_session.add(
        InjectionLedgerEntry(
            run=graph.run,
            fault=graph.fault,
            adapter="docker",
            target=DEFAULT_TARGET,
            state=InjectionState.PENDING,
            forward_operation={"operation": "pause"},
            inverse_operation=inverse,
            pre_injection_state={"paused": False},
            actor="operator",
        )
    )

    # Act / Assert
    _expect_integrity_error(db_session)
