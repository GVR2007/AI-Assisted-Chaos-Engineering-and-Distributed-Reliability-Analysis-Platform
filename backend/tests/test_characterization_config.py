"""Configuration behaviour the validation-unification fixes must not change.

Committed green before any fix. These pin the contract both readers of
CHAOS_DATABASE_URL already honour, so that unifying their validation cannot
quietly tighten or loosen what a valid deployment may use.
"""

from __future__ import annotations

import pytest

from chaos_platform.db.engine import (
    DATABASE_URL_ENV,
    DatabaseConfigurationError,
    database_url,
    parse_database_url,
)
from chaos_platform.settings import load_settings

GOOD_DSNS = [
    "postgresql://chaos:pw@localhost:5432/chaos",
    "postgresql+psycopg://chaos:pw@localhost:5432/chaos",
    "postgresql+asyncpg://chaos:pw@db.internal:6432/chaos_platform",
]


@pytest.mark.parametrize("dsn", GOOD_DSNS)
def test_a_valid_dsn_is_accepted_by_both_readers(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange
    monkeypatch.setenv(DATABASE_URL_ENV, dsn)

    # Assert - neither path may start rejecting a legitimate deployment
    assert load_settings().database_url.get_secret_value() == dsn
    assert parse_database_url(database_url()).drivername.startswith("postgresql")


def test_an_absent_variable_is_refused_by_both_readers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)

    # Assert - neither may fall back to a default
    with pytest.raises(Exception, match=DATABASE_URL_ENV):
        load_settings()
    with pytest.raises(DatabaseConfigurationError, match=DATABASE_URL_ENV):
        database_url()


def test_a_non_postgres_dsn_is_refused_by_both_readers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv(DATABASE_URL_ENV, "mysql://u:p@localhost:3306/db")

    # Assert
    with pytest.raises(Exception, match=DATABASE_URL_ENV):
        load_settings()
    with pytest.raises(DatabaseConfigurationError):
        parse_database_url(database_url())


def test_the_observability_defaults_still_load(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: tightening URL validation must not reject the shipped defaults.
    for name in (
        "CHAOS_PROMETHEUS_BASE_URL",
        "CHAOS_TEMPO_BASE_URL",
        "CHAOS_LOKI_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)

    # Act
    settings = load_settings()

    # Assert
    assert str(settings.prometheus_base_url).startswith("http://localhost:9090")
    assert str(settings.tempo_base_url).startswith("http://localhost:3200")
    assert str(settings.loki_base_url).startswith("http://localhost:3100")


@pytest.mark.parametrize(
    "url",
    [
        "http://observability.internal:9090",
        "http://observability.internal:9090/prefix",
        "https://prom.example.com",
    ],
)
def test_ordinary_backend_urls_are_still_accepted(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    # Arrange / Act / Assert
    monkeypatch.setenv("CHAOS_PROMETHEUS_BASE_URL", url)
    assert load_settings() is not None
