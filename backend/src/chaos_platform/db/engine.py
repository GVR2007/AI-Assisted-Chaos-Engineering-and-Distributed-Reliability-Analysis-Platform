"""Engine and session construction.

The connection URL comes from the environment so that nothing in the source
tree ever holds a credential. The default points at a local Postgres with no
password, which works under the usual local trust authentication and fails
loudly anywhere else rather than silently using a baked-in secret.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL_ENV = "CHAOS_PLATFORM_DATABASE_URL"
DEFAULT_DATABASE_URL = "postgresql+psycopg://chaos@localhost:5432/chaos_platform"
SUPPORTED_BACKEND = "postgresql"


class DatabaseConfigurationError(RuntimeError):
    """The configured database URL cannot be used by the platform."""


def database_url(environ: Mapping[str, str] | None = None) -> str:
    """Return the configured database URL, falling back to the local default.

    An empty or whitespace-only variable is treated as unset: an exported but
    blank variable is a deployment mistake, not a request for an empty DSN.
    """
    source = os.environ if environ is None else environ
    configured = source.get(DATABASE_URL_ENV, "").strip()
    return configured or DEFAULT_DATABASE_URL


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
