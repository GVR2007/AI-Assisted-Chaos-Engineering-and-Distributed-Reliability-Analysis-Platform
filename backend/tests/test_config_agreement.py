"""The two readers of CHAOS_DATABASE_URL must agree on what is valid.

The settings model validates the DSN for the API; db.engine validates it for
the migration tooling. When they disagree, one component refuses to start
while the other connects happily - which is how `make migrate` came to accept
the repository's published placeholder password.
"""

from __future__ import annotations

import pytest

from chaos_platform.db.engine import (
    DATABASE_URL_ENV,
    DatabaseConfigurationError,
    database_url,
    parse_database_url,
)
from chaos_platform.settings import SettingsError, load_settings

#: Each of these must be refused by BOTH readers, not just one.
UNUSABLE_DSNS = [
    pytest.param("postgresql://u:replace-me-with-a-password@h:5432/db", id="placeholder"),
    pytest.param("postgresql://u:pw with spaces@h:5432/db", id="whitespace-password"),
    pytest.param("postgresql://", id="no-host-or-database"),
    pytest.param("postgresql://h:5432", id="no-database"),
    pytest.param("mysql://u:p@h:3306/db", id="wrong-scheme"),
]


@pytest.mark.parametrize("dsn", UNUSABLE_DSNS)
def test_both_readers_refuse_the_same_unusable_dsn(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange
    monkeypatch.setenv(DATABASE_URL_ENV, dsn)

    # Act
    try:
        load_settings()
        settings_accepted = True
    except SettingsError:
        settings_accepted = False
    try:
        parse_database_url(database_url())
        tooling_accepted = True
    except DatabaseConfigurationError:
        tooling_accepted = False

    # Assert - agreement first, then that they agree on "no"
    assert settings_accepted == tooling_accepted, (
        f"the readers disagree on {dsn!r}: "
        f"settings={'accepts' if settings_accepted else 'refuses'}, "
        f"tooling={'accepts' if tooling_accepted else 'refuses'}"
    )
    assert settings_accepted is False


def test_a_dsn_that_only_parsing_can_reject_is_still_refused() -> None:
    # Arrange: a non-numeric port passes the textual rule - urlsplit does not
    # validate the port until it is read - so make_url is what catches it.
    with pytest.raises(DatabaseConfigurationError, match="malformed"):
        parse_database_url("postgresql+psycopg://u:p@host:notaport/db")


def test_an_unencoded_slash_in_the_password_is_refused() -> None:
    # Arrange: the '/' misparses into the path, so the "database" is really
    # the tail of a credential. Accepting it defers the failure to first use.
    with pytest.raises(DatabaseConfigurationError, match="percent-encode"):
        parse_database_url("postgresql://u:pw/x@localhost:5432/db")
