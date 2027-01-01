"""FastAPI application factory.

The only route this module declares is a service-identity root endpoint.
FastAPI also serves its own /docs, /redoc and /openapi.json. The operational
health endpoint is owned by task 24, the database, schema and migrations by
task 2, and authentication by task 44. What this module does own is the
startup contract: no application is built from an invalid environment.
"""

from fastapi import FastAPI

from . import SERVICE_NAME, __version__
from .settings import (
    Settings,
    configure_logging,
    load_settings,
    log_settings,
    log_unknown_variables,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: already-validated settings. When omitted they are loaded
            from the environment.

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

    @app.get("/")
    def read_root() -> dict[str, str]:
        """Identify the service and its version."""
        return {"service": SERVICE_NAME, "version": __version__}

    return app


app = create_app()
