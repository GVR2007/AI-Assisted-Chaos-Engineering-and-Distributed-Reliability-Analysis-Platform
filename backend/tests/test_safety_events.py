"""The safety-event append API and the append-only guarantee behind it."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from chaos_platform.db.enums import (
    SafetyEventKind,
    SafetyEventSeverity,
    SafetyEventSource,
)
from chaos_platform.db.models import SafetyEvent
from chaos_platform.db.models.safety import ACTOR_MAX_LENGTH
from chaos_platform.safety import (
    MissingActorError,
    MissingSummaryError,
    SafetyEventError,
    append_safety_event,
    normalise_actor,
)
from sample_rows import build_graph

CONTROL_PLANE_ENTRY = {
    "kind": SafetyEventKind.EMERGENCY_STOP,
    "severity": SafetyEventSeverity.CRITICAL,
    "source": SafetyEventSource.CONTROL_PLANE,
    "summary": "Emergency stop requested",
}


def _count(session: Session) -> int:
    return session.execute(
        select(func.count()).select_from(SafetyEvent)
    ).scalar_one()


def test_append_records_the_actor_on_the_entry(db_session: Session) -> None:
    # Arrange / Act
    event = append_safety_event(
        db_session, actor="operator@chaos.local", **CONTROL_PLANE_ENTRY
    )

    # Assert
    assert event.actor == "operator@chaos.local"
    assert event.id is not None
    assert event.created_at is not None


def test_append_works_without_a_run_for_control_plane_audit_entries(
    db_session: Session,
) -> None:
    # Design section 9: task 44 writes entries that belong to no single run.
    # Arrange / Act
    event = append_safety_event(
        db_session, actor="api-token:ops", **CONTROL_PLANE_ENTRY
    )

    # Assert
    assert event.run_id is None
    assert event.source is SafetyEventSource.CONTROL_PLANE


def test_append_attaches_a_run_scoped_entry_to_its_run(db_session: Session) -> None:
    # Arrange
    graph = build_graph(db_session)

    # Act
    event = append_safety_event(
        db_session,
        actor="orchestrator",
        run_id=graph.run.id,
        kind=SafetyEventKind.GUARD_BREACH,
        severity=SafetyEventSeverity.WARNING,
        source=SafetyEventSource.ORCHESTRATOR,
        summary="Non-target error rate above 25%",
        target="demo-gateway",
    )

    # Assert
    assert event.run_id == graph.run.id


@pytest.mark.parametrize("actor", [None, "", "   ", "\t\n"])
def test_append_without_an_actor_fails(db_session: Session, actor: str | None) -> None:
    # Arrange
    before = _count(db_session)

    # Act / Assert
    with pytest.raises(MissingActorError):
        append_safety_event(db_session, actor=actor, **CONTROL_PLANE_ENTRY)
    assert _count(db_session) == before


def test_append_with_an_oversized_actor_fails(db_session: Session) -> None:
    # Arrange
    actor = "a" * (ACTOR_MAX_LENGTH + 1)

    # Act / Assert
    with pytest.raises(SafetyEventError, match="limit is"):
        append_safety_event(db_session, actor=actor, **CONTROL_PLANE_ENTRY)


@pytest.mark.parametrize("summary", ["", "   "])
def test_append_without_a_summary_fails(db_session: Session, summary: str) -> None:
    # Act / Assert
    with pytest.raises(MissingSummaryError):
        append_safety_event(
            db_session,
            actor="operator",
            kind=SafetyEventKind.CONTROL_ACTION,
            severity=SafetyEventSeverity.INFO,
            source=SafetyEventSource.CONTROL_PLANE,
            summary=summary,
        )


def test_append_trims_surrounding_whitespace_from_the_actor() -> None:
    # Act / Assert
    assert normalise_actor("  operator@chaos.local  ") == "operator@chaos.local"


def test_append_copies_the_detail_mapping(db_session: Session) -> None:
    # A stored audit entry must not change because the caller reused its dict.
    # Arrange
    detail = {"reason": "guard breach"}

    # Act
    event = append_safety_event(
        db_session, actor="operator", detail=detail, **CONTROL_PLANE_ENTRY
    )
    detail["reason"] = "rewritten"

    # Assert
    assert event.detail == {"reason": "guard breach"}


def test_a_blank_actor_is_refused_by_the_database_too(db_session: Session) -> None:
    # The API is the supported path, but the column must not accept a blank
    # actor from any other writer either.
    # Arrange
    db_session.add(
        SafetyEvent(
            actor="   ",
            kind=SafetyEventKind.CONTROL_ACTION,
            severity=SafetyEventSeverity.INFO,
            source=SafetyEventSource.CONTROL_PLANE,
            summary="written around the append API",
        )
    )

    # Act / Assert
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_an_appended_entry_cannot_be_updated(db_session: Session) -> None:
    # Arrange
    event = append_safety_event(db_session, actor="operator", **CONTROL_PLANE_ENTRY)

    # Act / Assert
    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(
            update(SafetyEvent)
            .where(SafetyEvent.id == event.id)
            .values(actor="someone-else")
        )
    db_session.rollback()


def test_an_appended_entry_cannot_be_deleted(db_session: Session) -> None:
    # Arrange
    event = append_safety_event(db_session, actor="operator", **CONTROL_PLANE_ENTRY)

    # Act / Assert
    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(delete(SafetyEvent).where(SafetyEvent.id == event.id))
    db_session.rollback()


def test_the_audit_log_cannot_be_wiped_wholesale(db_session: Session) -> None:
    # Arrange: a FOR EACH ROW trigger does not fire on a whole-table wipe, so
    # DELETE being blocked says nothing about whether the log can be emptied.
    append_safety_event(db_session, actor="operator", **CONTROL_PLANE_ENTRY)
    db_session.flush()
    wipe = text(f"TRUNCATE TABLE {SafetyEvent.__tablename__}")  # noqa: S608

    # Act / Assert
    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(wipe)
    db_session.rollback()
