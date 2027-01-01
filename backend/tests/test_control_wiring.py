"""The wiring the other control tests replace with a stand-in.

Every other control test injects a session factory, so the real one -- the
code that actually runs in production -- would otherwise be the only part of
this package with no test at all.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from chaos_platform.app import _default_session_factory, create_app
from chaos_platform.control.routes import _session
from control_support import RecordingSession, build_settings


class _Request:
    """The slice of fastapi.Request the session dependency reads."""

    def __init__(self, factory: object) -> None:
        self.app = type("App", (), {"state": type("State", (), {})()})()
        self.app.state.session_factory = factory


def test_the_default_session_factory_is_built_from_the_settings() -> None:
    """Lazily: create_engine does not connect, so this needs no database."""
    factory = _default_session_factory(build_settings())

    assert isinstance(factory, sessionmaker)


def test_an_app_built_without_a_factory_still_serves_its_identity_route() -> None:
    """A control route needs a database; the identity route must not.

    The factory is deferred for exactly this reason: an unreachable database
    should fail at the first control request, not at import.
    """
    from fastapi.testclient import TestClient

    app = create_app(build_settings())

    with TestClient(app) as client:
        assert client.get("/").status_code == 200


def test_the_session_dependency_commits_when_the_route_succeeds() -> None:
    session = RecordingSession()
    dependency = _session(_Request(lambda: session))

    assert next(dependency) is session
    with pytest.raises(StopIteration):
        next(dependency)

    assert session.committed == 1
    assert session.rolled_back == 0


def test_the_session_dependency_rolls_back_when_the_route_raises() -> None:
    """An action that failed must not leave half its audit entry behind."""
    session = RecordingSession()
    dependency = _session(_Request(lambda: session))
    next(dependency)

    with pytest.raises(RuntimeError):
        dependency.throw(RuntimeError("the route blew up"))

    assert session.rolled_back == 1
    assert session.committed == 0
