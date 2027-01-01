"""A real Postgres for the schema tests.

The schema leans on Postgres-only behaviour — JSONB, a partial unique index,
a plpgsql trigger — so testing it against SQLite would test something the
platform never runs on.

Two ways to get one, in order of preference:

* ``CHAOS_TEST_DATABASE_URL`` points at a server the suite may create and
  drop throwaway databases on. CI sets it to a service container.
* Otherwise the suite starts its own container on a non-default port, with a
  password generated for the session, and removes it afterwards.

The variable is deliberately not the application's own
``CHAOS_DATABASE_URL``: this suite drops databases, and must never
inherit a URL someone exported to point at real data.

This module also installs the obviously-fake application environment every
backend test needs. The settings loader reads the real process environment, so
a test module that imports the application needs those variables in place
*before* import time; assigning them in this module body guarantees that,
because pytest imports ``conftest.py`` first. None of the values are real
credentials and none reaches a service.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from chaos_platform.db.engine import create_db_engine
from chaos_platform.settings import ENV_PREFIX
from project_paths import ALEMBIC_INI, MIGRATIONS_DIR

# Pointing the loader at a tracked empty file keeps a developer's real
# backend/.env out of the suite without relying on a missing path, which the
# loader refuses. The file is deliberately extension-less: .gitignore excludes
# every *.env variant, so an `.env`-suffixed fixture would not reach CI.
_EMPTY_ENV_FILE: Final = str(
    Path(__file__).resolve().parent / "fixtures" / "empty_env_file"
)

TEST_ENVIRONMENT: Final[dict[str, str]] = {
    "CHAOS_ENV_FILE": _EMPTY_ENV_FILE,
    "CHAOS_DATABASE_URL": "postgresql://chaos:fake-test-password@localhost:5432/chaos_test",
    "CHAOS_API_AUTH_TOKEN": "fake-test-api-token-0123456789",
}

os.environ.update(TEST_ENVIRONMENT)

#: Variables this harness owns rather than the application. Clearing them per
#: test would fight the session-scoped Postgres fixtures that read them.
HARNESS_PREFIX: Final = "CHAOS_TEST_"


@pytest.fixture(autouse=True)
def baseline_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install exactly the baseline application environment around each test.

    Clearing every application CHAOS_* variable first matters: without it a
    developer who exports one inherits it into the suite, and an exported
    default can mask a wrong default by supplying the expected value from the
    shell. Harness variables are left alone.
    """
    stale = [
        key
        for key in os.environ
        if key.upper().startswith(ENV_PREFIX)
        and not key.upper().startswith(HARNESS_PREFIX)
    ]
    for name in stale:
        monkeypatch.delenv(name, raising=False)
    for name, value in TEST_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


EXTERNAL_URL_ENV = "CHAOS_TEST_DATABASE_URL"
#: Opting out must be deliberate. Without this, a machine with no Postgres
#: silently skipped every migration, round-trip and actor test - the whole of
#: task 2's acceptance criterion - and the suite still exited 0.
SKIP_OPT_OUT_ENV = "CHAOS_ALLOW_SKIPPING_SCHEMA_TESTS"
POSTGRES_IMAGE = "postgres:16-alpine"
# Deliberately not 5432: the suite must never reach a Postgres the developer
# is using for anything else.
HOST_PORT = int(os.environ.get("CHAOS_TEST_POSTGRES_PORT", "54329"))
CONTAINER_NAME = f"chaos-platform-test-postgres-{HOST_PORT}"
CONTAINER_USER = "chaos_test"
ADMIN_DATABASE = "postgres"
DOCKER_TIMEOUT_SECONDS = 120
STARTUP_TIMEOUT_SECONDS = 90
PULL_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class PostgresServer:
    """A server the suite may create and drop databases on."""

    base_url: URL

    def url_for(self, database: str) -> str:
        """Return the URL of one database on this server."""
        return self.base_url.set(database=database).render_as_string(
            hide_password=False
        )

    @property
    def admin_url(self) -> str:
        """URL of the maintenance database used to create and drop others."""
        return self.base_url.render_as_string(hide_password=False)


def _docker(
    *args: str, timeout: int = DOCKER_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    """Run one docker command, capturing its output."""
    return subprocess.run(  # noqa: S603 - fixed argv, never a shell
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _refuse_or_skip(message: str) -> None:
    """Fail, unless skipping was opted into deliberately.

    These tests ARE task 2's acceptance criterion, so a green run that quietly
    omitted them is a false pass. Every route to "no Postgres" comes through
    here - no Docker, and a server that never answers - so neither can turn a
    missing acceptance check into a passing build.
    """
    if os.environ.get(SKIP_OPT_OUT_ENV, "").strip():
        pytest.skip(message)
    pytest.fail(
        f"{message}. Set {SKIP_OPT_OUT_ENV}=1 to skip them deliberately.",
        pytrace=False,
    )


def _unavailable_reason() -> str | None:
    """Return why Docker cannot be used, or None when it can."""
    try:
        daemon = _docker("info", "--format", "{{.ServerVersion}}", timeout=30)
    except FileNotFoundError:
        return "docker is not installed"
    except subprocess.TimeoutExpired:
        return "docker did not respond within 30s"
    if daemon.returncode != 0:
        return f"the docker daemon is unreachable: {daemon.stderr.strip()[:200]}"

    if _docker("image", "inspect", POSTGRES_IMAGE, timeout=30).returncode == 0:
        return None
    pull = _docker("pull", POSTGRES_IMAGE, timeout=PULL_TIMEOUT_SECONDS)
    if pull.returncode != 0:
        return f"{POSTGRES_IMAGE} cannot be pulled: {pull.stderr.strip()[:200]}"
    return None


def _start_container(password: str) -> None:
    """Start the test container, replacing any leftover of the same name."""
    _docker("rm", "--force", CONTAINER_NAME)
    started = _docker(
        "run", "--detach", "--rm",
        "--name", CONTAINER_NAME,
        "--env", f"POSTGRES_USER={CONTAINER_USER}",
        "--env", f"POSTGRES_PASSWORD={password}",
        "--env", f"POSTGRES_DB={ADMIN_DATABASE}",
        "--publish", f"127.0.0.1:{HOST_PORT}:5432",
        POSTGRES_IMAGE,
        # An ephemeral database needs no crash safety and starts far faster.
        "-c", "fsync=off",
    )
    if started.returncode != 0:
        pytest.skip(f"{POSTGRES_IMAGE} would not start: {started.stderr.strip()[:300]}")


def _wait_until_accepting_connections(server: PostgresServer) -> None:
    """Block until the server answers over TCP, or skip the suite."""
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    last_error = "never attempted"
    while time.monotonic() < deadline:
        engine = create_db_engine(server.admin_url)
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except OperationalError as error:
            last_error = str(error)[:200]
            time.sleep(0.5)
        finally:
            engine.dispose()
    _refuse_or_skip(f"Postgres never accepted connections: {last_error}")


def _container_server() -> Iterator[PostgresServer]:
    """Start a throwaway Postgres container and yield its details."""
    reason = _unavailable_reason()
    if reason is not None:
        _refuse_or_skip(
            f"the schema tests need Postgres: set {EXTERNAL_URL_ENV}, "
            f"or make Docker usable ({reason})"
        )

    # Generated per session, so no test credential is ever written down.
    password = secrets.token_urlsafe(24)
    _start_container(password)
    server = PostgresServer(
        make_url(
            f"postgresql+psycopg://{CONTAINER_USER}:{password}"
            f"@127.0.0.1:{HOST_PORT}/{ADMIN_DATABASE}"
        )
    )
    try:
        _wait_until_accepting_connections(server)
        yield server
    finally:
        _docker("rm", "--force", CONTAINER_NAME)


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[PostgresServer]:
    """The Postgres the schema tests run against, for the whole session."""
    external = os.environ.get(EXTERNAL_URL_ENV, "").strip()
    if not external:
        yield from _container_server()
        return

    server = PostgresServer(make_url(external))
    _wait_until_accepting_connections(server)
    yield server


@pytest.fixture(scope="session")
def make_database(postgres_server: PostgresServer) -> Iterator[Callable[[str], str]]:
    """Return a factory creating throwaway databases, dropped afterwards."""
    created: list[str] = []
    admin = create_db_engine(postgres_server.admin_url).execution_options(
        isolation_level="AUTOCOMMIT"
    )

    def create(name: str) -> str:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        created.append(name)
        return postgres_server.url_for(name)

    try:
        yield create
    finally:
        with admin.connect() as connection:
            for name in created:
                connection.execute(
                    text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                )
        admin.dispose()


@pytest.fixture(scope="session")
def alembic_config() -> Callable[[str], Config]:
    """Return a factory building an Alembic config aimed at one database."""

    def build(url: str) -> Config:
        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(MIGRATIONS_DIR))
        config.set_main_option("sqlalchemy.url", url)
        return config

    return build


@pytest.fixture(scope="session")
def migrated_url(
    make_database: Callable[[str], str], alembic_config: Callable[[str], Config]
) -> str:
    """A database at the head revision, shared by the model tests."""
    url = make_database("chaos_models")
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture(scope="session")
def engine(migrated_url: str) -> Iterator[Engine]:
    """An engine bound to the migrated database."""
    created = create_db_engine(migrated_url)
    try:
        yield created
    finally:
        created.dispose()


@pytest.fixture
def db_session(engine: Engine) -> Iterator[Session]:
    """A session whose work is rolled back, so tests cannot leak into each other.

    ``expire_on_commit`` is off to match the application's session factory: a
    commit inside a test must not turn its objects into database round trips
    the test never asked for.
    """
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
