"""Engine and session construction.

The connection URL comes from the environment so that nothing in the source
tree ever holds a credential. There is deliberately no default: the settings
module refuses to boot when the variable is absent, and a second mechanism
that quietly connected to localhost instead would make an unset variable mean
two different things depending on which component read it first.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, sessionmaker

#: The same variable the settings module reads, so one database has one name.
DATABASE_URL_ENV = "CHAOS_DATABASE_URL"
SUPPORTED_BACKEND = "postgresql"


class DatabaseConfigurationError(RuntimeError):
    """The configured database URL cannot be used by the platform."""


def database_url(environ: Mapping[str, str] | None = None) -> str:
    """Return the configured database URL, or refuse.

    An empty or whitespace-only variable counts as unset: an exported but blank
    variable is a deployment mistake, not a request for an empty DSN.

    Raises:
        DatabaseConfigurationError: when the variable is absent or blank.
    """
    source = os.environ if environ is None else environ
    configured = source.get(DATABASE_URL_ENV, "").strip()
    if not configured:
        raise DatabaseConfigurationError(
            f"{DATABASE_URL_ENV} is not set; the platform database has no default"
        )
    return configured


def parse_database_url(url: str) -> URL:
    """Parse and validate a database URL, failing fast on an unusable one."""
    try:
        parsed = make_url(url)
    except ArgumentError as error:
        raise DatabaseConfigurationError(f"malformed database URL: {error}") from error

    if parsed.get_backend_name() != SUPPORTED_BACKEND:
        raise DatabaseConfigurationError(
            f"{SUPPORTED_BACKEND} is required, got {parsed.get_backend_name()!r}"
        )
    if not parsed.database:
        raise DatabaseConfigurationError("database URL names no database")
    return parsed


def create_db_engine(url: str | None = None, *, echo: bool = False) -> Engine:
    """Build an engine for ``url``, or for the configured URL when omitted."""
    validated = parse_database_url(url if url is not None else database_url())
    return create_engine(validated, echo=echo, pool_pre_ping=True, future=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a session factory bound to ``engine``."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Run a unit of work, committing on success and rolling back on error."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
