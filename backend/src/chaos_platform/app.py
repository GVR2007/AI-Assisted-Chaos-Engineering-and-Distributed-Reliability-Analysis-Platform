"""FastAPI application factory.

This module declares a service-identity root endpoint and mounts the control
plane from :mod:`chaos_platform.control`. FastAPI also serves its own /docs,
/redoc and /openapi.json. The operational health endpoint is owned by task
24 and the database, schema and migrations by task 2. What this module owns
is the startup contract: no application is built from an invalid
environment, and nothing that changes state is mounted without its guards.
"""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI

from . import SERVICE_NAME, __version__
from .control.rate_limit import RateLimiter
from .control.routes import build_router
from .settings import (
    Settings,
    configure_logging,
    load_settings,
    log_settings,
    log_unknown_variables,
)


def _default_session_factory(settings: Settings) -> Callable[[], Any]:
    """Build the session factory lazily, so importing this module needs no
    database and a misconfigured one fails at the first request rather than
    at import time."""
    from .db.engine import create_db_engine, create_session_factory

    return create_session_factory(
        create_db_engine(settings.database_url.get_secret_value())
    )


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: Callable[[], Any] | None = None,
    rate_limiter: RateLimiter | None = None,
) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: already-validated settings. When omitted they are loaded
            from the environment.
        session_factory: produces a database session per request. Injected by
            tests; built from the settings when omitted.
        rate_limiter: the per-endpoint limiter. Injected by tests so the
            clock can be controlled; a default one is built when omitted.

    Raises:
        SettingsError: when the environment is missing a required variable or
            carries an invalid value. Booting a half-configured control plane
            is worse than not booting at all, so this is fatal by design.
    """
    resolved = load_settings() if settings is None else settings
    configure_logging(resolved)
    log_unknown_variables()
    log_settings(resolved)

    app = FastAPI(
        title="Chaos Platform",
        version=__version__,
        docs_url="/docs",
    )
    app.state.settings = resolved
    app.state.rate_limiter = (
        RateLimiter() if rate_limiter is None else rate_limiter
    )
    # Deferred: a control-plane route asks for a session, the identity route
    # does not, so an app built without a reachable database still serves /.
    app.state.session_factory = (
        (lambda: _default_session_factory(resolved)())
        if session_factory is None
        else session_factory
    )

    @app.get("/")
    def read_root() -> dict[str, str]:
        """Identify the service and its version."""
        return {"service": SERVICE_NAME, "version": __version__}

    app.include_router(build_router())
    return app


app = create_app()
