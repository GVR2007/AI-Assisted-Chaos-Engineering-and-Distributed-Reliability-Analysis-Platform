"""Task 44 acceptance, part 5.

  "each accepted control action appears in the safety-event log with its
   actor."

Against the real schema, because the safety-event table is Postgres-specific
(JSONB) and append-only by trigger. A test against a stand-in would assert
that the code calls a function, not that the entry survives the database.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from chaos_platform.control import Principal, Role, record_control_action
from chaos_platform.control.audit import CRITICAL_ACTIONS
from chaos_platform.db.enums import (
    SafetyEventKind,
    SafetyEventSeverity,
    SafetyEventSource,
)
from chaos_platform.db.models import SafetyEvent
from chaos_platform.control.routes import _session
from control_support import build_app, client_for, operator, viewer
from sample_rows import build_graph

INJECT_BODY = {"kind": "network_latency", "target": "checkout", "severity": 3}
STOP_BODY = {"reason": "the demo is on fire"}


def _entries(session: Session) -> list[SafetyEvent]:
    return list(
        session.execute(
            select(SafetyEvent).order_by(SafetyEvent.created_at)
        ).scalars()
    )


def _count(session: Session) -> int:
    return session.execute(select(func.count()).select_from(SafetyEvent)).scalar_one()


@pytest.fixture
def app_with(db_session: Session):
    """An app whose control routes write to the test's real session."""

    def build():
        app, _ = build_app(session=db_session)

        def _use_the_test_session():
            yield db_session

        app.dependency_overrides[_session] = _use_the_test_session
        return app

    return build


# --------------------------------------------------------------------------
# The recorder itself.
# --------------------------------------------------------------------------


def test_a_control_action_is_recorded_with_its_actor(db_session: Session) -> None:
    entry = record_control_action(
        db_session,
        principal=Principal(role=Role.OPERATOR),
        action="inject",
        summary="accepted network_latency at severity 3 against checkout",
        target="checkout",
    )

    assert entry.actor == "control-plane:operator"
    assert entry.kind is SafetyEventKind.CONTROL_ACTION
    assert entry.source is SafetyEventSource.CONTROL_PLANE


def test_the_action_name_is_stored_in_the_entry_detail(db_session: Session) -> None:
    entry = record_control_action(
        db_session,
        principal=Principal(role=Role.OPERATOR),
        action="emergency_stop",
        summary="emergency stop requested: testing",
    )

    assert entry.detail["action"] == "emergency_stop"


def test_an_emergency_stop_is_recorded_as_critical(db_session: Session) -> None:
    """A routine injection and a stop must not read the same in the log."""
    stop = record_control_action(
        db_session,
        principal=Principal(role=Role.OPERATOR),
        action="emergency_stop",
        summary="stop",
    )
    inject = record_control_action(
        db_session,
        principal=Principal(role=Role.OPERATOR),
        action="inject",
        summary="inject",
    )

    assert stop.severity is SafetyEventSeverity.CRITICAL
    assert inject.severity is SafetyEventSeverity.INFO


def test_the_critical_action_set_is_pinned() -> None:
    assert CRITICAL_ACTIONS == {"emergency_stop"}


def test_the_actor_cannot_be_supplied_by_the_caller(db_session: Session) -> None:
    """The actor comes from the authenticated principal, so a request body
    cannot name somebody else as the actor."""
    entry = record_control_action(
        db_session,
        principal=Principal(role=Role.VIEWER),
        action="read",
        summary="read",
        detail={"actor": "somebody-else"},
    )

    assert entry.actor == "control-plane:viewer"


# --------------------------------------------------------------------------
# Through the routes, which is what the criterion asks about.
# --------------------------------------------------------------------------


def test_an_accepted_injection_appears_in_the_log(
    app_with, db_session: Session
) -> None:
    before = _count(db_session)

    with client_for(app_with()) as client:
        response = client.post("/control/faults", json=INJECT_BODY, headers=operator())

    assert response.status_code == 202
    entries = _entries(db_session)
    assert _count(db_session) == before + 1
    assert entries[-1].actor == "control-plane:operator"
    assert entries[-1].target == "checkout"
    assert entries[-1].detail["kind"] == "network_latency"
    assert entries[-1].detail["severity"] == 3


def test_an_accepted_emergency_stop_appears_in_the_log(
    app_with, db_session: Session
) -> None:
    before = _count(db_session)

    with client_for(app_with()) as client:
        response = client.post(
            "/control/emergency-stop", json=STOP_BODY, headers=operator()
        )

    assert response.status_code == 202
    entries = _entries(db_session)
    assert _count(db_session) == before + 1
    assert entries[-1].severity is SafetyEventSeverity.CRITICAL
    assert "the demo is on fire" in entries[-1].summary


def test_an_accepted_abort_appears_in_the_log_against_its_run(
    app_with, db_session: Session
) -> None:
    # Arrange: a real run, because safety_event.run_id is a foreign key.
    run_id = build_graph(db_session).run.id

    with client_for(app_with()) as client:
        response = client.post(
            "/control/runs/abort",
            json={"run_id": str(run_id), "reason": "wrong target"},
            headers=operator(),
        )

    assert response.status_code == 202
    assert _entries(db_session)[-1].run_id == run_id


def test_aborting_an_unknown_run_is_a_404_and_writes_no_entry(
    app_with, db_session: Session
) -> None:
    """Found by the database: safety_event.run_id is a foreign key, so an
    unknown id used to reach the insert and fail with a 500 -- and the
    rollback took the audit entry with it."""
    before = _count(db_session)

    with client_for(app_with()) as client:
        response = client.post(
            "/control/runs/abort",
            json={"run_id": str(uuid4()), "reason": "wrong target"},
            headers=operator(),
        )

    assert response.status_code == 404
    assert _count(db_session) == before


def test_every_state_changing_endpoint_writes_one_entry(
    app_with, db_session: Session
) -> None:
    """The criterion says *each* accepted action, so none may be silent."""
    run_id = build_graph(db_session).run.id
    before = _count(db_session)

    with client_for(app_with()) as client:
        client.post("/control/faults", json=INJECT_BODY, headers=operator())
        client.post("/control/emergency-stop", json=STOP_BODY, headers=operator())
        client.post(
            "/control/runs/abort",
            json={"run_id": str(run_id), "reason": "r"},
            headers=operator(),
        )

    assert _count(db_session) == before + 3


# --------------------------------------------------------------------------
# A refused action must leave no trace of having happened.
# --------------------------------------------------------------------------


def test_an_unauthenticated_attempt_writes_no_entry(
    app_with, db_session: Session
) -> None:
    """The log records what was done, not what was attempted and refused.

    An attempt that never reached the action must not read in the log as an
    action that did.
    """
    before = _count(db_session)

    with client_for(app_with()) as client:
        assert client.post("/control/faults", json=INJECT_BODY).status_code == 401

    assert _count(db_session) == before


def test_a_refused_viewer_attempt_writes_no_entry(
    app_with, db_session: Session
) -> None:
    before = _count(db_session)

    with client_for(app_with()) as client:
        assert (
            client.post(
                "/control/faults", json=INJECT_BODY, headers=viewer()
            ).status_code
            == 403
        )

    assert _count(db_session) == before


def test_a_malformed_body_writes_no_entry(app_with, db_session: Session) -> None:
    before = _count(db_session)

    with client_for(app_with()) as client:
        assert (
            client.post(
                "/control/faults",
                json={"kind": "kernel_panic", "target": "x", "severity": 3},
                headers=operator(),
            ).status_code
            == 422
        )

    assert _count(db_session) == before


def test_a_severity_outside_the_scale_writes_no_entry(
    app_with, db_session: Session
) -> None:
    before = _count(db_session)

    with client_for(app_with()) as client:
        assert (
            client.post(
                "/control/faults",
                json={"kind": "network_latency", "target": "x", "severity": 9},
                headers=operator(),
            ).status_code
            == 422
        )

    assert _count(db_session) == before
