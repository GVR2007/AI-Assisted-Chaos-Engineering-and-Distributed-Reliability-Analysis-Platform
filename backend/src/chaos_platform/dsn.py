"""One validator for the platform's database URL.

Two components read ``CHAOS_DATABASE_URL``: the settings model, for the API,
and the migration tooling. They used to validate it separately, with different
rules, so a DSN carrying the repository's published placeholder password was
refused by the API and accepted by ``make migrate``. One component refusing to
start while another connects happily is worse than either outcome alone.

This module is that single rule. It deliberately depends on nothing else in
the package, so both readers can use it without one importing the other - and
so running a migration never requires an API credential.
"""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

#: Every secret line in .env.example carries this marker. A value that still
#: contains it was copied, not configured.
PLACEHOLDER_MARKER: Final = "replace-me"

DATABASE_URL_SCHEMES: Final = (
    "postgresql://",
    "postgresql+psycopg://",
    "postgresql+asyncpg://",
)


class InvalidDatabaseUrl(ValueError):
    """The database URL cannot be used. The message never quotes the value."""


def validate_database_url(dsn: str) -> str:
    """Return the DSN unchanged, or raise with a reason that omits the value.

    Raises:
        InvalidDatabaseUrl: the reason names what is wrong, never the DSN,
            because it carries a password.
    """
    if not dsn.startswith(DATABASE_URL_SCHEMES):
        schemes = ", ".join(DATABASE_URL_SCHEMES)
        raise InvalidDatabaseUrl(f"must be a PostgreSQL DSN, one of {schemes}")
    if PLACEHOLDER_MARKER in dsn.lower():
        raise InvalidDatabaseUrl(
            f"still holds the {PLACEHOLDER_MARKER!r} placeholder from "
            ".env.example; generate a real value"
        )
    if any(character.isspace() for character in dsn):
        raise InvalidDatabaseUrl("must not contain whitespace")
    try:
        parts = urlsplit(dsn)
    except ValueError:
        # urlsplit quotes the whole netloc - credentials included - when it
        # rejects one, for instance on NFKC-normalising characters.
        raise InvalidDatabaseUrl("is not a well-formed URL") from None
    if not parts.hostname:
        raise InvalidDatabaseUrl("must name a host")
    database = parts.path.strip("/")
    if not database:
        raise InvalidDatabaseUrl("must name a database")
    if "/" in database:
        # An unencoded '/' in the password misparses into the path, so the
        # "database" is really the tail of a credential.
        raise InvalidDatabaseUrl(
            "must percent-encode any '/' in the user or password"
        )
    return dsn
