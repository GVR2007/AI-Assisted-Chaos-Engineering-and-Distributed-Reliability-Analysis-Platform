"""Task 44 acceptance, parts 1 and 2.

  "An unauthenticated state-changing request is refused including emergency
   stop, a viewer token cannot inject a fault."

Emergency stop is listed separately in the criterion because it is the
endpoint most likely to be exempted for operational convenience. It is not
exempt: an unauthenticated emergency stop is a denial-of-service endpoint
available to anyone who can reach the port.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from chaos_platform.control import Principal, Role, resolve_role
from chaos_platform.control.auth import STATE_CHANGING_ROLES
from control_support import (
    OPERATOR_TOKEN,
    VIEWER_TOKEN,
    build_app,
    build_settings,
    client_for,
    operator,
    viewer,
)

INJECT_BODY = {"kind": "network_latency", "target": "checkout", "severity": 3}
STOP_BODY = {"reason": "the demo is on fire"}
ABORT_BODY = {"run_id": str(uuid4()), "reason": "wrong target"}

#: Every endpoint that changes state, with a valid body for each.
STATE_CHANGING = [
    pytest.param("/control/faults", INJECT_BODY, id="inject"),
    pytest.param("/control/emergency-stop", STOP_BODY, id="emergency-stop"),
    pytest.param("/control/runs/abort", ABORT_BODY, id="abort-run"),
]


# --------------------------------------------------------------------------
# Unauthenticated.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "body"), STATE_CHANGING)
def test_an_unauthenticated_state_change_is_refused(
    path: str, body: dict
) -> None:
    app, session = build_app()

    with client_for(app) as client:
        response = client.post(path, json=body)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    # Nothing was recorded, because nothing was done.
    assert session.added == []


@pytest.mark.parametrize(("path", "body"), STATE_CHANGING)
@pytest.mark.parametrize(
    "header",
    [
        {"Authorization": "Bearer wrong-token-0123456789"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic operator-token-0123456789"},
        {"Authorization": "operator-token-0123456789"},
        {"Authorization": f"Bearer {OPERATOR_TOKEN[:-1]}"},
    ],
)
def test_a_bad_credential_is_refused_like_a_missing_one(
    path: str, body: dict, header: dict[str, str]
) -> None:
    """Including a token one character short: a prefix is not a match."""
    app, session = build_app()

    with client_for(app) as client:
        response = client.post(path, json=body, headers=header)

    assert response.status_code == 401
    assert session.added == []


def test_a_trailing_space_in_the_header_is_the_same_token() -> None:
    """Not a bypass, and not a second token: HTTP itself strips it.

    Worth pinning, because the obvious expectation is a refusal. Header
    values are trimmed of surrounding whitespace before anything in this
    package sees them, so there is nothing here to compare strictly.
    """
    app, _ = build_app()

    with client_for(app) as client:
        response = client.post(
            "/control/emergency-stop",
            json=STOP_BODY,
            headers={"Authorization": f"Bearer {OPERATOR_TOKEN} "},
        )

    assert response.status_code == 202


def test_the_refusal_does_not_say_whether_the_token_was_recognised() -> None:
    """A different message for "unknown token" would confirm a guess."""
    app, _ = build_app()

    with client_for(app) as client:
        missing = client.post("/control/emergency-stop", json=STOP_BODY)
        wrong = client.post(
            "/control/emergency-stop",
            json=STOP_BODY,
            headers={"Authorization": "Bearer definitely-not-the-token"},
        )

    assert missing.status_code == wrong.status_code == 401
    assert missing.json() == wrong.json()


def test_emergency_stop_is_not_exempt_from_authentication() -> None:
    """Called out separately because it is the likeliest to be exempted."""
    app, _ = build_app()

    with client_for(app) as client:
        assert client.post("/control/emergency-stop", json=STOP_BODY).status_code == 401


def test_the_identity_route_stays_open() -> None:
    """The control plane is guarded; service identity is not a state change."""
    app, _ = build_app()

    with client_for(app) as client:
        assert client.get("/").status_code == 200


# --------------------------------------------------------------------------
# Authenticated but not authorised.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "body"), STATE_CHANGING)
def test_a_viewer_token_cannot_change_state(path: str, body: dict) -> None:
    """403, not 401: the caller is known, and known not to be permitted."""
    app, session = build_app()

    with client_for(app) as client:
        response = client.post(path, json=body, headers=viewer())

    assert response.status_code == 403
    assert session.added == []


def test_a_viewer_token_cannot_inject_a_fault() -> None:
    """The criterion's own wording, asserted on its own."""
    app, session = build_app()

    with client_for(app) as client:
        response = client.post("/control/faults", json=INJECT_BODY, headers=viewer())

    assert response.status_code == 403
    assert session.added == []


def test_an_operator_token_may_change_state() -> None:
    """The control: refusing everybody would pass every test above."""
    app, session = build_app()

    with client_for(app) as client:
        response = client.post("/control/faults", json=INJECT_BODY, headers=operator())

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert len(session.added) == 1


def test_a_viewer_token_may_read() -> None:
    """The viewer role has to be worth something, or it is just a refusal."""
    app, _ = build_app()

    with client_for(app) as client:
        response = client.get("/control/whoami", headers=viewer())

    assert response.status_code == 200
    assert response.json()["role"] == "viewer"


# --------------------------------------------------------------------------
# Token resolution.
# --------------------------------------------------------------------------


def test_each_token_resolves_to_its_own_role() -> None:
    settings = build_settings()

    assert resolve_role(OPERATOR_TOKEN, settings) is Role.OPERATOR
    assert resolve_role(VIEWER_TOKEN, settings) is Role.VIEWER


@pytest.mark.parametrize("token", ["", "   ", "nope", OPERATOR_TOKEN[:-1]])
def test_an_unknown_token_resolves_to_no_role(token: str) -> None:
    assert resolve_role(token, build_settings()) is None


def test_an_unset_viewer_token_means_the_role_does_not_exist() -> None:
    """Not that everybody is a viewer, and not that "" is a viewer token."""
    settings = build_settings(api_viewer_token=None)

    assert resolve_role("", settings) is None
    assert resolve_role(VIEWER_TOKEN, settings) is None
    assert resolve_role(OPERATOR_TOKEN, settings) is Role.OPERATOR


def test_a_viewer_token_equal_to_the_operator_token_is_refused_at_load() -> None:
    """Identical tokens would make the weaker role grant the stronger one."""
    with pytest.raises(ValidationError) as caught:
        build_settings(api_viewer_token=OPERATOR_TOKEN)

    assert "differ" in str(caught.value)


def test_only_the_operator_role_may_change_state() -> None:
    """Pins the authority table: a new role does not get write access free."""
    assert STATE_CHANGING_ROLES == {Role.OPERATOR}
    assert Principal(role=Role.OPERATOR).may_change_state is True
    assert Principal(role=Role.VIEWER).may_change_state is False


def test_the_actor_string_is_derived_from_the_role_not_the_token() -> None:
    """A credential must never be written into an append-only log."""
    actor = Principal(role=Role.OPERATOR).actor

    assert actor == "control-plane:operator"
    assert OPERATOR_TOKEN not in actor


def test_tokens_are_compared_in_constant_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timing defence has no functional signature, so assert the call.

    `==` on a secret leaks its length and its matching prefix to anyone who
    can time the endpoint, but it is functionally identical to
    hmac.compare_digest -- swapping one for the other passes every other test
    in this file. So this one asserts that the comparison actually goes
    through compare_digest, which is the only observable difference.
    """
    # Arrange
    from chaos_platform.control import auth

    calls: list[tuple[str, str]] = []
    real = auth.hmac.compare_digest

    def recording(left: str, right: str) -> bool:
        calls.append((left, right))
        return real(left, right)

    settings = build_settings()
    monkeypatch.setattr(auth.hmac, "compare_digest", recording)

    # Act
    assert resolve_role(OPERATOR_TOKEN, settings) is Role.OPERATOR

    # Assert
    assert calls, "the token was compared without hmac.compare_digest"
    assert any(OPERATOR_TOKEN in pair for pair in calls)


def test_both_tokens_are_compared_even_when_the_first_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Short-circuiting on the operator token would leak, by timing, both
    which token matched and whether a viewer token is configured at all."""
    # Arrange: settings built first, because its own validator compares the
    # two tokens and would be counted here.
    from chaos_platform.control import auth

    settings = build_settings()
    comparisons = 0
    real = auth.hmac.compare_digest

    def counting(left: str, right: str) -> bool:
        nonlocal comparisons
        comparisons += 1
        return real(left, right)

    monkeypatch.setattr(auth.hmac, "compare_digest", counting)

    # Act
    resolve_role(OPERATOR_TOKEN, settings)

    # Assert: the viewer token was checked too, despite the early match.
    assert comparisons == 2
