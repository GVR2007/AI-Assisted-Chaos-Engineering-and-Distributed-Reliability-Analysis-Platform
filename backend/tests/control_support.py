"""Shared scaffolding for the control-plane tests.

Builds an app with its database session and its clock injected, so the
guards can be tested without a server, a Docker daemon or real time.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chaos_platform.app import create_app
from chaos_platform.control.rate_limit import RateLimiter
from chaos_platform.control.routes import _session
from chaos_platform.settings import Settings

OPERATOR_TOKEN = "operator-token-0123456789"
VIEWER_TOKEN = "viewer-token-9876543210"
DATABASE_URL = "postgresql+psycopg://user:pass@localhost:5432/chaos"


class FakeClock:
    """A clock the test moves by hand."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def build_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": DATABASE_URL,
        "api_auth_token": OPERATOR_TOKEN,
        "api_viewer_token": VIEWER_TOKEN,
        **overrides,
    }
    return Settings(**values)


class RecordingSession:
    """A stand-in session that records what was added, for the tests that
    are about the guards rather than about the log."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.committed = 0
        self.rolled_back = 0
        self.closed = False

    def add(self, entry: Any) -> None:
        self.added.append(entry)

    def flush(self) -> None:
        """A real flush would assign defaults; nothing here needs them."""

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    def close(self) -> None:
        self.closed = True


def build_app(
    *,
    settings: Settings | None = None,
    session: Any | None = None,
    limiter: RateLimiter | None = None,
) -> tuple[FastAPI, Any]:
    """An app wired to ``session``, which the test keeps a handle on."""
    resolved_session = RecordingSession() if session is None else session
    app = create_app(
        settings if settings is not None else build_settings(),
        session_factory=lambda: resolved_session,
        rate_limiter=limiter,
    )

    def _use_the_test_session() -> Iterator[Any]:
        """Yield the test's session and leave its lifecycle to the test."""
        yield resolved_session

    app.dependency_overrides[_session] = _use_the_test_session
    return app, resolved_session


def client_for(app: FastAPI) -> TestClient:
    """A synchronous client that drives the app in-process.

    TestClient rather than a bare httpx.Client: ASGITransport is async-only,
    and these tests are about the guards, not about concurrency.
    """
    return TestClient(app, base_url="http://control.test")


def operator() -> dict[str, str]:
    return {"Authorization": f"Bearer {OPERATOR_TOKEN}"}


def viewer() -> dict[str, str]:
    return {"Authorization": f"Bearer {VIEWER_TOKEN}"}
