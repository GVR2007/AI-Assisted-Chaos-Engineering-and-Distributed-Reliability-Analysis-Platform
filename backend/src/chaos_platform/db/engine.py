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

from ..dsn import InvalidDatabaseUrl, validate_database_url

#: The same variable the settings module reads, so one database has one name.
DATABASE_URL_ENV = "CHAOS_DATABASE_URL"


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
    """Parse and validate a database URL, failing fast on an unusable one.

    The usability rule is shared with the settings model, so the API and the
    migration tooling cannot disagree about which DSNs are acceptable.
    """
    try:
        validate_database_url(url)
    except InvalidDatabaseUrl as error:
        raise DatabaseConfigurationError(f"unusable database URL: {error}") from None
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        # Reached only for what the shared rule cannot see without parsing,
        # such as a non-numeric port; make_url raises ValueError for that, so
        # catching ArgumentError alone let it escape uncaught. The original
        # message is deliberately not interpolated: it can quote parts of the
        # DSN, and this one carries a password.
        raise DatabaseConfigurationError(
            "malformed database URL: it could not be parsed"
        ) from None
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
