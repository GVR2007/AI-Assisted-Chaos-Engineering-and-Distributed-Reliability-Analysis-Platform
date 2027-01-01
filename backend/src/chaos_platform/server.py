"""Run the control plane with the configured host, port and log level.

Without this the API settings were validated and then read by nothing: the
localhost bind came from uvicorn's default rather than from
``CHAOS_API_HOST``, and ``CHAOS_API_PORT`` changed nothing at all.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .settings import Settings, load_settings

#: Import string rather than the object, so uvicorn owns process startup.
APPLICATION_TARGET = "chaos_platform.app:app"

Runner = Callable[..., Any]


def serve(settings: Settings, runner: Runner | None = None) -> None:
    """Start the API server on the configured address.

    Args:
        settings: validated settings supplying host, port and log level.
        runner: the server entry point. Injected in tests so the wiring can be
            asserted without binding a socket.
    """
    run = runner if runner is not None else _uvicorn_run
    run(
        APPLICATION_TARGET,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
    )


def _uvicorn_run(target: str, **options: Any) -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(target, **options)


def main() -> None:  # pragma: no cover
    """Entry point for ``python -m chaos_platform``."""
    serve(load_settings())
