"""Issue #18: the control plane must accept exactly what the allowlist permits.

Found by trial-merging task-12 and task-44, not by reviewing either: both
branches are self-consistent and fully green alone. `routes.py` declared its
own 1-5 severity scale while the fault catalog -- "the only source of actions
the system will ever execute" -- supports a different set of levels per
adapter, because design section 8 documents only some of them.

The consequence was not a rejected request. It was `202 Accepted` plus a
safety-event entry reading "accepted service_termination at severity 4
against checkout" for a fault that can never be injected: the append-only log
that exists to record what happened would assert something that did not.

These tests compare the two directly, for every pair, so a value can never
again be right in one place and wrong in the other.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chaos_platform.control.routes import InjectRequest
from chaos_platform.db.enums import FaultKind
from chaos_platform.faults import (
    SEVERITY_RANGE,
    FaultNotPermittedError,
    action_for,
    severity_parameters,
)

EVERY_PAIR = [
    pytest.param(kind, severity, id=f"{kind.value}-{severity}")
    for kind in FaultKind
    for severity in SEVERITY_RANGE
]


def _allowlist_permits(kind: FaultKind, severity: int) -> bool:
    try:
        severity_parameters(kind, severity)
    except FaultNotPermittedError:
        return False
    return True


def _route_accepts(kind: FaultKind, severity: int) -> bool:
    try:
        InjectRequest(kind=kind, target="checkout", severity=severity)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(("kind", "severity"), EVERY_PAIR)
def test_the_route_accepts_exactly_what_the_allowlist_permits(
    kind: FaultKind, severity: int
) -> None:
    """The whole matrix, both directions.

    Accepting less than the allowlist permits would refuse legitimate faults;
    accepting more is what issue #18 was.
    """
    assert _route_accepts(kind, severity) == _allowlist_permits(kind, severity)


@pytest.mark.parametrize(
    ("kind", "severity"),
    [
        pytest.param(FaultKind.SERVICE_TERMINATION, 1, id="termination-1"),
        pytest.param(FaultKind.SERVICE_TERMINATION, 2, id="termination-2"),
        pytest.param(FaultKind.SERVICE_TERMINATION, 4, id="termination-4"),
        pytest.param(FaultKind.TEMPORARY_UNAVAILABILITY, 4, id="unavailability-4"),
        pytest.param(FaultKind.TEMPORARY_UNAVAILABILITY, 5, id="unavailability-5"),
    ],
)
def test_the_five_pairs_the_issue_named_are_refused(
    kind: FaultKind, severity: int
) -> None:
    """Named individually, so a regression points at the reported case."""
    with pytest.raises(ValidationError):
        InjectRequest(kind=kind, target="checkout", severity=severity)


def test_the_refusal_says_which_levels_the_adapter_does_support() -> None:
    """An operator has to learn what they may ask for instead."""
    with pytest.raises(ValidationError) as caught:
        InjectRequest(
            kind=FaultKind.SERVICE_TERMINATION, target="checkout", severity=4
        )

    assert "supports 3, 5" in str(caught.value)


@pytest.mark.parametrize("kind", list(FaultKind))
def test_every_adapter_still_accepts_the_levels_it_does_support(
    kind: FaultKind,
) -> None:
    """The control: refusing everything would satisfy the tests above."""
    for severity in action_for(kind).supported_severities:
        assert _route_accepts(kind, severity), (kind, severity)


def test_the_route_does_not_keep_its_own_copy_of_the_severity_scale() -> None:
    """The cause, not the symptom.

    Two modules declaring the same constant is how the values came to differ
    in the first place, so the duplicate is asserted gone rather than merely
    corrected.

    Checked in the source, because at runtime there is nothing to see: a
    re-declared ``MINIMUM_SEVERITY: Final = 1`` is the *same object* as the
    imported one -- CPython caches small integers -- so an identity or
    equality assertion here passes with the duplicate restored. Verified:
    the first version of this test did exactly that.
    """
    # Arrange
    import inspect

    from chaos_platform.control import routes

    source = inspect.getsource(routes)

    # Assert: the names are imported, never assigned, in this module.
    for name in ("MINIMUM_SEVERITY", "MAXIMUM_SEVERITY"):
        assert f"{name}: Final =" not in source, f"{name} is re-declared here"
        assert f"{name} =" not in source, f"{name} is re-declared here"
        assert name in source, f"{name} should still be imported and used"


# --------------------------------------------------------------------------
# End to end: the consequence the issue was actually about.
# --------------------------------------------------------------------------


def test_a_refused_pair_is_not_recorded_as_an_accepted_action(
    db_session,
) -> None:
    """The defect was not a rejected request; it was an accepted one.

    `POST /control/faults` answered 202 and appended "accepted
    service_termination at severity 4" to a log that cannot be edited
    afterwards. An append-only record of something that never happened is
    worse than no record.
    """
    # Arrange
    from sqlalchemy import func, select

    from chaos_platform.control.routes import _session
    from chaos_platform.db.models import SafetyEvent
    from control_support import build_app, client_for, operator

    app, _ = build_app(session=db_session)

    def _use_the_test_session():
        yield db_session

    app.dependency_overrides[_session] = _use_the_test_session

    def count() -> int:
        return db_session.execute(
            select(func.count()).select_from(SafetyEvent)
        ).scalar_one()

    before = count()

    # Act
    with client_for(app) as client:
        response = client.post(
            "/control/faults",
            json={
                "kind": "service_termination",
                "target": "checkout",
                "severity": 4,
            },
            headers=operator(),
        )

    # Assert: refused, and nothing claims it happened.
    assert response.status_code == 422
    assert count() == before


def test_a_permitted_pair_is_still_accepted_and_recorded(db_session) -> None:
    """The control, against the same stack."""
    # Arrange
    from sqlalchemy import func, select

    from chaos_platform.control.routes import _session
    from chaos_platform.db.models import SafetyEvent
    from control_support import build_app, client_for, operator

    app, _ = build_app(session=db_session)

    def _use_the_test_session():
        yield db_session

    app.dependency_overrides[_session] = _use_the_test_session
    before = db_session.execute(
        select(func.count()).select_from(SafetyEvent)
    ).scalar_one()

    # Act
    with client_for(app) as client:
        response = client.post(
            "/control/faults",
            json={
                "kind": "service_termination",
                "target": "checkout",
                "severity": 3,
            },
            headers=operator(),
        )

    # Assert
    assert response.status_code == 202
    assert (
        db_session.execute(select(func.count()).select_from(SafetyEvent)).scalar_one()
        == before + 1
    )
