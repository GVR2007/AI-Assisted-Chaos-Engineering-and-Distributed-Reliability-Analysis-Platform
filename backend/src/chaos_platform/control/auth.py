"""Who is calling, and what that permits.

Two roles, per design section 9: an **operator** may change state, a
**viewer** may only read. The roles are tokens rather than accounts because
the control plane is a single-operator tool bound to localhost; there is no
user store to authenticate against and inventing one would be the larger
risk.

Three properties this module is responsible for:

* **A token is compared in constant time.** ``==`` on a secret leaks its
  length and its matching prefix to anyone who can time the endpoint.
* **An absent token grants nothing.** No default, no anonymous fallback, and
  an unset viewer token means the viewer role does not exist rather than that
  anyone is a viewer.
* **Authorisation is separate from authentication.** Knowing *who* is calling
  is not the same as deciding what they may do, so the role check is its own
  dependency and a route must ask for it explicitly.
"""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..settings import Settings

LOGGER: Final = logging.getLogger(__name__)

UNAUTHENTICATED_DETAIL: Final = "a bearer token is required"
FORBIDDEN_DETAIL: Final = "this token does not permit that action"

#: Sent with a 401 so a client knows which scheme to use.
AUTHENTICATE_HEADER: Final = {"WWW-Authenticate": "Bearer"}


class Role(StrEnum):
    """What a token's holder may do."""

    OPERATOR = "operator"
    """May change state: inject, abort, emergency stop."""

    VIEWER = "viewer"
    """May read. Every state-changing endpoint refuses this role."""


#: Roles permitted to change state. Kept as data so a new role cannot acquire
#: write access merely by being added to the enum.
STATE_CHANGING_ROLES: Final[frozenset[Role]] = frozenset({Role.OPERATOR})


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller, as recorded in the safety-event log."""

    role: Role

    @property
    def actor(self) -> str:
        """The actor string written to the safety log for this caller.

        Derived from the role, never from the token: an actor must be
        recordable in an append-only log that people read, and a credential
        must never be the thing written there.
        """
        return f"control-plane:{self.role.value}"

    @property
    def may_change_state(self) -> bool:
        return self.role in STATE_CHANGING_ROLES


#: auto_error=False so a missing header reaches this module, which refuses it
#: with the same shape as a wrong one.
_bearer = HTTPBearer(auto_error=False)


def _matches(candidate: str, expected: str | None) -> bool:
    """Constant-time comparison that treats an unset expectation as no match."""
    if not expected:
        return False
    return hmac.compare_digest(candidate, expected)


def resolve_role(token: str, settings: Settings) -> Role | None:
    """The role ``token`` grants, or ``None``.

    Both tokens are always compared, so the time taken does not reveal which
    one was checked first or whether a viewer token is configured at all.
    """
    operator = _matches(token, settings.api_auth_token.get_secret_value())
    viewer = _matches(
        token,
        settings.api_viewer_token.get_secret_value()
        if settings.api_viewer_token is not None
        else None,
    )
    if operator:
        return Role.OPERATOR
    if viewer:
        return Role.VIEWER
    return None


def authenticate(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Resolve the caller, or refuse with 401.

    A missing token and a wrong token are refused identically, so the
    response does not say whether a credential was recognised.
    """
    settings: Settings = request.app.state.settings
    token = credentials.credentials if credentials is not None else ""
    role = resolve_role(token, settings) if token else None
    if role is None:
        # The token is never logged, and neither is a prefix of it.
        LOGGER.warning(
            "refused an unauthenticated request to %s %s",
            request.method,
            request.url.path,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=UNAUTHENTICATED_DETAIL,
            headers=dict(AUTHENTICATE_HEADER),
        )
    return Principal(role=role)


def require_operator(
    request: Request, principal: Principal = Depends(authenticate)
) -> Principal:
    """Refuse any caller that may not change state.

    Separate from :func:`authenticate` on purpose: a route that forgets this
    dependency is still authenticated but unauthorised, and that distinction
    is what the viewer role is for.
    """
    if not principal.may_change_state:
        LOGGER.warning(
            "refused a %s token on %s %s",
            principal.role.value,
            request.method,
            request.url.path,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        )
    return principal
