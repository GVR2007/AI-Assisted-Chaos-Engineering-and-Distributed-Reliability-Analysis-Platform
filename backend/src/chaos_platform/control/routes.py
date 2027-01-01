"""The control-plane endpoints, and the order their guards run in.

Every state-changing route carries the same four steps, in this order:

1. **Authenticate**, so an anonymous caller never reaches anything else.
2. **Authorise**, so a viewer token is refused before any work begins.
3. **Rate-limit**, counted per principal so one role cannot spend another's
   allowance. After authentication on purpose: an unauthenticated flood must
   not consume the operator's budget.
4. **Audit**, in the same transaction as the action, so an action cannot
   succeed unrecorded.

The actions themselves belong to later tasks -- injection to the adapters,
abort and emergency stop to the orchestrator. What is wired here is the
boundary: these routes accept, check, record and hand off.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from ..db.enums import FaultKind
from ..db.models import Run
from ..faults import (
    MAXIMUM_SEVERITY,
    MINIMUM_SEVERITY,
    FaultNotPermittedError,
    severity_parameters,
)
from .audit import record_control_action
from .auth import Principal, authenticate, require_operator
from .rate_limit import (
    ABORT_RUN,
    EMERGENCY_STOP,
    INJECT,
    READ,
    RateLimiter,
    RateLimitExceeded,
)

LOGGER: Final = logging.getLogger(__name__)

CONTROL_PREFIX: Final = "/control"
RETRY_AFTER_HEADER: Final = "Retry-After"

MAXIMUM_TARGET_LENGTH: Final = 200
MAXIMUM_REASON_LENGTH: Final = 500


class InjectRequest(BaseModel):
    """A request to inject one fault, checked against the allowlist.

    The severity bounds come from :mod:`chaos_platform.faults`, and the
    per-adapter rules come from the catalog itself. A copy of the 1-5 scale
    here accepted five combinations the allowlist refuses -- service
    termination at 1, 2 and 4, temporary unavailability at 4 and 5 -- so the
    control plane answered 202 and wrote an audit entry saying it had
    accepted a fault that could never be injected (issue #18).

    The catalog is "the only source of actions the system will ever
    execute", so it is the thing asked, rather than a second opinion kept in
    step by hand.
    """

    model_config = ConfigDict(extra="forbid")

    kind: FaultKind
    target: str = Field(min_length=1, max_length=MAXIMUM_TARGET_LENGTH)
    severity: int = Field(ge=MINIMUM_SEVERITY, le=MAXIMUM_SEVERITY)
    run_id: UUID | None = None

    @model_validator(mode="after")
    def _require_an_action_the_allowlist_permits(self) -> InjectRequest:
        """Refuse a pair the catalog does not define, with its own reason.

        The registry's message names the levels the adapter does support, so
        an operator is told what to ask for instead.
        """
        try:
            severity_parameters(self.kind, self.severity)
        except FaultNotPermittedError as refusal:
            raise ValueError(str(refusal)) from None
        return self


class EmergencyStopRequest(BaseModel):
    """A request to stop everything now."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=MAXIMUM_REASON_LENGTH)


class AbortRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    reason: str = Field(min_length=1, max_length=MAXIMUM_REASON_LENGTH)


def _enforce_limit(request: Request, endpoint: str, principal: Principal) -> None:
    """Spend one unit of this principal's allowance for this endpoint."""
    limiter: RateLimiter = request.app.state.rate_limiter
    try:
        limiter.check(endpoint, principal.actor)
    except RateLimitExceeded as exceeded:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exceeded),
            headers={RETRY_AFTER_HEADER: str(exceeded.retry_after)},
        ) from exceeded


def _session(request: Request) -> Session:
    """A session for one request, committed by the route that used it."""
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def build_router() -> APIRouter:
    """The control-plane routes."""
    router = APIRouter(prefix=CONTROL_PREFIX, tags=["control"])

    @router.post("/faults", status_code=status.HTTP_202_ACCEPTED)
    def inject_fault(
        request: Request,
        payload: InjectRequest,
        principal: Annotated[Principal, Depends(require_operator)],
        session: Annotated[Session, Depends(_session)],
    ) -> dict[str, Any]:
        """Accept a fault injection. Operator only, and the tightest limit."""
        _enforce_limit(request, INJECT, principal)
        record_control_action(
            session,
            principal=principal,
            action=INJECT,
            summary=(
                f"accepted {payload.kind.value} at severity {payload.severity}"
                f" against {payload.target}"
            ),
            target=payload.target,
            run_id=payload.run_id,
            detail={
                "kind": payload.kind.value,
                "severity": payload.severity,
            },
        )
        return {
            "accepted": True,
            "kind": payload.kind.value,
            "target": payload.target,
            "severity": payload.severity,
            "actor": principal.actor,
        }

    @router.post("/emergency-stop", status_code=status.HTTP_202_ACCEPTED)
    def emergency_stop(
        request: Request,
        payload: EmergencyStopRequest,
        principal: Annotated[Principal, Depends(require_operator)],
        session: Annotated[Session, Depends(_session)],
    ) -> dict[str, Any]:
        """Stop everything. Authenticated like any other state change.

        Deliberately not exempt: an unauthenticated emergency stop is a
        denial-of-service endpoint that anyone who can reach the port may
        use, which is a larger risk than an operator having to present the
        token they already hold.
        """
        _enforce_limit(request, EMERGENCY_STOP, principal)
        record_control_action(
            session,
            principal=principal,
            action=EMERGENCY_STOP,
            summary=f"emergency stop requested: {payload.reason}",
            detail={"reason": payload.reason},
        )
        return {"accepted": True, "actor": principal.actor}

    @router.post("/runs/abort", status_code=status.HTTP_202_ACCEPTED)
    def abort_run(
        request: Request,
        payload: AbortRunRequest,
        principal: Annotated[Principal, Depends(require_operator)],
        session: Annotated[Session, Depends(_session)],
    ) -> dict[str, Any]:
        """Abort one run.

        The run is looked up first. Without that, an unknown id reached the
        safety log, whose run_id is a foreign key, and the request failed
        with a 500 from an integrity error rather than a 404 -- and the
        rollback took the audit entry with it.
        """
        _enforce_limit(request, ABORT_RUN, principal)
        if session.get(Run, payload.run_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"no run with id {payload.run_id}",
            )
        record_control_action(
            session,
            principal=principal,
            action=ABORT_RUN,
            summary=f"abort requested for run {payload.run_id}: {payload.reason}",
            run_id=payload.run_id,
            detail={"reason": payload.reason},
        )
        return {"accepted": True, "run_id": str(payload.run_id)}

    @router.get("/whoami")
    def whoami(
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> dict[str, str]:
        """Report the calling role. Readable by either role."""
        _enforce_limit(request, READ, principal)
        return {"role": principal.role.value, "actor": principal.actor}

    return router
