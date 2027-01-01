"""Migrations must apply and roll back cleanly against a real database."""

from __future__ import annotations

from collections.abc import Callable

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from chaos_platform.db import Base
from chaos_platform.db.engine import create_db_engine

from project_paths import MIGRATIONS_DIR

ALEMBIC_BOOKKEEPING_TABLE = "alembic_version"


def _table_names(url: str) -> set[str]:
    engine = create_db_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_creates_every_mapped_table(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> None:
    # Arrange
    url = make_database("chaos_upgrade")

    # Act
    command.upgrade(alembic_config(url), "head")

    # Assert: the migrations and the models agree on the table set.
    assert set(Base.metadata.tables) <= _table_names(url)


def test_head_matches_the_models_with_no_pending_changes(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> None:
    # A passing upgrade proves nothing if the models have drifted past it;
    # `alembic check` fails when autogenerate would still produce operations.
    # Arrange
    url = make_database("chaos_drift")
    config = alembic_config(url)
    command.upgrade(config, "head")

    # Act / Assert
    command.check(config)


def test_downgrade_to_base_leaves_no_schema_behind(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> None:
    # Arrange
    url = make_database("chaos_downgrade")
    config = alembic_config(url)
    command.upgrade(config, "head")

    # Act
    command.downgrade(config, "base")

    # Assert: only Alembic's own bookkeeping table survives.
    assert _table_names(url) == {ALEMBIC_BOOKKEEPING_TABLE}


def test_schema_can_be_rebuilt_after_a_full_rollback(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> None:
    # A downgrade that leaves an orphan type or function passes the table
    # check above and then breaks the next upgrade. This is that check.
    # Arrange
    url = make_database("chaos_rebuild")
    config = alembic_config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    # Act
    command.upgrade(config, "head")

    # Assert
    assert set(Base.metadata.tables) <= _table_names(url)


def test_downgrade_removes_the_append_only_trigger(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> None:
    # Arrange
    url = make_database("chaos_trigger")
    config = alembic_config(url)
    command.upgrade(config, "head")
    engine = create_db_engine(url)
    query = text("SELECT count(*) FROM pg_trigger WHERE tgname = :name")

    # Act / Assert
    try:
        with engine.connect() as connection:
            present = connection.execute(
                query, {"name": "safety_event_append_only"}
            ).scalar_one()
        assert present == 1

        command.downgrade(config, "0001_core_schema")
        with engine.connect() as connection:
            remaining = connection.execute(
                query, {"name": "safety_event_append_only"}
            ).scalar_one()
        assert remaining == 0
    finally:
        engine.dispose()


def test_every_revision_is_reachable_from_a_single_head() -> None:
    # Two heads mean an accidental branch, which `upgrade head` refuses.
    # Arrange
    script = ScriptDirectory(str(MIGRATIONS_DIR))

    # Act
    heads = script.get_heads()

    # Assert
    assert len(heads) == 1
