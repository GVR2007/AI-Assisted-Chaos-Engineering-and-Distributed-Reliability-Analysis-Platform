"""FastAPI application factory.

The skeleton deliberately exposes only a service-identity root endpoint.
The operational health endpoint is owned by task 24, and the database,
schema and migrations by task 2.
"""

from fastapi import FastAPI

from . import SERVICE_NAME, __version__


def create_app() -> FastAPI:
    """Build the FastAPI application."""
    app = FastAPI(
        title="Chaos Platform",
        version=__version__,
        docs_url="/docs",
    )

    @app.get("/")
    def read_root() -> dict[str, str]:
        """Identify the service and its version."""
        return {"service": SERVICE_NAME, "version": __version__}

    return app


app = create_app()
