"""Pieces every demo service shares: identity routes and error translation."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from ..errors import DependencyError, DependencyTimeout, Overloaded, UpstreamRejected
from ..policies import HopPolicy
from ..telemetry import current_trace_id

SERVICE_UNAVAILABLE = 503
GATEWAY_TIMEOUT = 504
TOO_MANY_REQUESTS = 429


def add_identity_routes(app: FastAPI, service_name: str) -> None:
    """Add the routes every service answers regardless of its dependencies."""

    @app.get("/")
    def read_root() -> dict[str, str]:
        return {"service": service_name, "trace_id": current_trace_id()}

    @app.get("/healthz")
    def read_health() -> dict[str, str]:
        """Liveness only: it must not depend on a faulted dependency."""
        return {"status": "ok", "service": service_name}


def as_http_error(exc: DependencyError, policy: HopPolicy) -> HTTPException:
    """Translate a dependency failure into the status its policy specifies."""
    if isinstance(exc, Overloaded):
        # Shedding is not the dependency being down; it is this hop's limit.
        return HTTPException(
            status_code=TOO_MANY_REQUESTS,
            detail=f"{policy.name} concurrency limit reached",
        )
    status = policy.failure_status or SERVICE_UNAVAILABLE
    if isinstance(exc, DependencyTimeout) and policy.failure_status is None:
        status = GATEWAY_TIMEOUT
    return HTTPException(status_code=status, detail=str(exc))


def as_rejection(exc: UpstreamRejected) -> HTTPException:
    """Pass a peer's refusal through unchanged; it is an answer, not an outage."""
    return HTTPException(status_code=exc.status_code, detail=exc.detail)
