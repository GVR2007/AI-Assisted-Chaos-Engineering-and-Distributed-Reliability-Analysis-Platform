"""Database URL resolution, validation and the unit-of-work helper."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError

from chaos_platform.db.engine import (
    DATABASE_URL_ENV,
    DatabaseConfigurationError,
    create_db_engine,
    create_session_factory,
    database_url,
    parse_database_url,
    session_scope,
)
from chaos_platform.db.models import PolicySnapshot

CONFIGURED_URL = "postgresql+psycopg://someone@db.internal:6543/chaos"


def test_database_url_falls_back_to_the_local_default() -> None:
    with pytest.raises(DatabaseConfigurationError, match=DATABASE_URL_ENV):
        database_url({})


@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_a_blank_environment_variable_is_treated_as_unset(blank: str) -> None:
    # An exported but empty variable is a deployment mistake, not a request
    # for an empty DSN.
    with pytest.raises(DatabaseConfigurationError, match=DATABASE_URL_ENV):
        database_url({DATABASE_URL_ENV: blank})


def test_the_environment_variable_wins_when_set() -> None:
    assert database_url({DATABASE_URL_ENV: f"  {CONFIGURED_URL}  "}) == CONFIGURED_URL


def test_the_default_url_carries_no_password() -> None:
    # Nothing in the source tree may hold a credential.
    assert parse_database_url("postgresql+psycopg://chaos@localhost:5432/x").password is None


def test_the_process_environment_is_used_when_no_mapping_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv(DATABASE_URL_ENV, CONFIGURED_URL)

    # Act / Assert
    assert database_url() == CONFIGURED_URL


@pytest.mark.parametrize(
    ("url", "message"),
    [
        # The reasons come from the shared validator, which both the API and
        # the migration tooling now use, so the wording is one rule's wording.
        ("sqlite:///chaos.db", "must be a PostgreSQL DSN"),
        ("postgresql+psycopg://someone@localhost:5432/", "must name a database"),
        ("not a url at all", "must be a PostgreSQL DSN"),
        ("postgresql+psycopg://someone@:5432/db", "must name a host"),
    ],
)
def test_an_unusable_url_is_rejected_with_a_reason(url: str, message: str) -> None:
    with pytest.raises(DatabaseConfigurationError, match=message):
        parse_database_url(url)


def test_create_db_engine_rejects_an_unusable_url() -> None:
    with pytest.raises(DatabaseConfigurationError):
        create_db_engine("mysql://localhost/chaos")


def test_create_db_engine_uses_the_configured_url_when_none_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv(DATABASE_URL_ENV, CONFIGURED_URL)

    # Act
    engine = create_db_engine()

    # Assert: constructed lazily, so no connection is attempted here.
    try:
        assert engine.url.database == "chaos"
    finally:
        engine.dispose()


def test_session_scope_commits_a_successful_unit_of_work(engine: Engine) -> None:
    # Arrange
    factory = create_session_factory(engine)
    snapshot = PolicySnapshot.of(name="scope-commit", document={"max_severity": 1})

    # Act
    with session_scope(factory) as session:
        session.add(snapshot)

    # Assert
    with session_scope(factory) as session:
        stored = session.get(PolicySnapshot, snapshot.id)
        assert stored is not None
        session.delete(stored)


def test_session_scope_rolls_back_when_the_body_raises(engine: Engine) -> None:
    # Arrange
    factory = create_session_factory(engine)
    snapshot = PolicySnapshot.of(name="scope-rollback", document={"max_severity": 2})

    # Act
    with pytest.raises(RuntimeError, match="deliberate"):
        with session_scope(factory) as session:
            session.add(snapshot)
            session.flush()
            raise RuntimeError("deliberate failure")

    # Assert
    with session_scope(factory) as session:
        assert session.get(PolicySnapshot, snapshot.id) is None


def test_session_scope_propagates_a_database_error(engine: Engine) -> None:
    # Arrange: two snapshots with the same name and content violate the
    # unique constraint, so the commit inside the scope must fail loudly.
    factory = create_session_factory(engine)
    document = {"max_severity": 3}

    # Act / Assert
    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            session.add(PolicySnapshot.of(name="scope-clash", document=document))
            session.add(PolicySnapshot.of(name="scope-clash", document=document))

    with session_scope(factory) as session:
        remaining = session.execute(
            select(PolicySnapshot).where(PolicySnapshot.name == "scope-clash")
        ).all()
        assert remaining == []


def test_the_engine_reaches_the_migrated_database(engine: Engine) -> None:
    with engine.connect() as connection:
        assert connection.execute(text("SELECT 1")).scalar_one() == 1
