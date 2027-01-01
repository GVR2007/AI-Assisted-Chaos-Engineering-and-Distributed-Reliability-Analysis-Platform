"""The demo-app Postgres is a container of its own, with credentials of its own.

Design section 9 requires the platform's Postgres and the demo-app's Postgres
to be separate containers with separate credentials, so this asserts the
separation structurally: demo-scoped container, volume, network and host
ports, credentials supplied only by ``DEMO_POSTGRES_*`` variables, and nothing
shared with any platform compose file that exists in the repository.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from compose_support import default_of as _default_of
from compose_support import host_ports as _host_ports
from compose_support import variable_of as _variable_of

DEMO_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DEMO_DIR.parent
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"
ENV_EXAMPLE = DEMO_DIR / ".env.example"

APPLICATION_SERVICES = ("gateway", "orders", "inventory", "payments")
DATABASE_SERVICES = ("orders", "inventory", "payments")
LOWEST_HOST_PORT = 18000

# Generic values a platform database would plausibly use. The demo must not
# share any of them, whatever the platform eventually picks.
FORBIDDEN_CREDENTIALS = frozenset(
    {"postgres", "chaos", "chaos_platform", "platform", "admin", "root"}
)

@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text())


def test_the_project_and_its_resources_are_demo_scoped(compose: dict[str, Any]) -> None:
    assert compose["name"] == "chaos-demo"
    assert compose["networks"]["demo"]["name"] == "chaos-demo-net"
    assert compose["volumes"]["demo-postgres-data"]["name"] == "chaos-demo-postgres-data"


def test_the_demo_defines_exactly_one_postgres_and_one_redis(
    compose: dict[str, Any],
) -> None:
    images = {
        name: service.get("image", "")
        for name, service in compose["services"].items()
    }
    postgres = [name for name, image in images.items() if image.startswith("postgres")]
    redis = [name for name, image in images.items() if image.startswith("redis")]

    assert postgres == ["demo-postgres"]
    assert redis == ["demo-redis"]


def test_the_demo_postgres_container_name_cannot_collide_with_the_platform(
    compose: dict[str, Any],
) -> None:
    postgres = compose["services"]["demo-postgres"]

    assert postgres["container_name"] == "chaos-demo-postgres"
    assert "demo" in postgres["container_name"]


def test_every_demo_postgres_credential_comes_from_a_demo_variable(
    compose: dict[str, Any],
) -> None:
    # Arrange
    environment = compose["services"]["demo-postgres"]["environment"]

    # Act
    sources = {
        key: _variable_of(value)
        for key, value in environment.items()
        if key.startswith("POSTGRES_")
    }

    # Assert: a platform variable can never be picked up here. POSTGRES_USER
    # is the bootstrap superuser; the services use the role 01-app-role.sh
    # creates, which is why the variables differ (issue #7).
    assert sources == {
        "POSTGRES_DB": "DEMO_POSTGRES_DB",
        "POSTGRES_USER": "DEMO_POSTGRES_SUPERUSER",
        "POSTGRES_PASSWORD": "DEMO_POSTGRES_SUPERUSER_PASSWORD",
    }


def test_the_demo_credentials_are_local_placeholders_that_no_platform_would_use(
    compose: dict[str, Any],
) -> None:
    # Arrange: both identities -- the bootstrap superuser and the app role.
    environment = compose["services"]["demo-postgres"]["environment"]
    values = [
        _default_of(environment[key])
        for key in (
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
            "DEMO_APP_DB_USER",
            "DEMO_APP_DB_PASSWORD",
        )
    ]
    password = _default_of(environment["POSTGRES_PASSWORD"])

    # Assert
    for value in values:
        assert value.startswith("demo"), f"{value!r} is not demo-scoped"
        assert value.lower() not in FORBIDDEN_CREDENTIALS
    assert "placeholder" in password, "the default password must read as a placeholder"


def test_the_services_reach_the_demo_postgres_and_nothing_else(
    compose: dict[str, Any],
) -> None:
    for name in DATABASE_SERVICES:
        environment = compose["services"][name]["environment"]
        assert environment["DEMO_POSTGRES_HOST"] == "demo-postgres"
        # No un-namespaced credential variable is passed to a demo service.
        assert not [
            key
            for key in environment
            if key.startswith("POSTGRES_") or key in {"PGPASSWORD", "DATABASE_URL"}
        ]


def test_the_demo_postgres_and_the_services_agree_on_their_credentials(
    compose: dict[str, Any],
) -> None:
    """The services and the role the server creates read the same variables.

    Not POSTGRES_USER: that is the bootstrap superuser, which no service may
    be handed. The shared pair is DEMO_APP_DB_USER / DEMO_APP_DB_PASSWORD,
    which the init scripts use to create the role and the services use to log
    in, so the two cannot drift apart.
    """
    # Arrange
    server = compose["services"]["demo-postgres"]["environment"]

    # Assert
    for name in DATABASE_SERVICES:
        client = compose["services"][name]["environment"]
        assert _variable_of(client["DEMO_POSTGRES_USER"]) == _variable_of(
            server["DEMO_APP_DB_USER"]
        )
        assert _variable_of(client["DEMO_POSTGRES_PASSWORD"]) == _variable_of(
            server["DEMO_APP_DB_PASSWORD"]
        )


def test_every_application_service_declares_which_service_it_is(
    compose: dict[str, Any],
) -> None:
    for name in APPLICATION_SERVICES:
        environment = compose["services"][name]["environment"]
        assert environment["DEMO_SERVICE"] == name
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" in environment


def test_host_ports_stay_out_of_the_way_of_other_work(compose: dict[str, Any]) -> None:
    for name, service in compose["services"].items():
        for port in _host_ports(service):
            assert int(_default_of(port)) >= LOWEST_HOST_PORT, name


def test_every_init_script_is_mounted_read_only_and_in_order(
    compose: dict[str, Any],
) -> None:
    """Order matters: the role exists before the schema grants name it."""
    # Arrange
    volumes = compose["services"]["demo-postgres"]["volumes"]

    # Assert
    for script in ("01-app-role.sh", "02-schema.sql", "03-grants.sh"):
        assert (
            f"./db/{script}:/docker-entrypoint-initdb.d/{script}:ro" in volumes
        ), script


def test_the_env_example_matches_the_compose_defaults(compose: dict[str, Any]) -> None:
    # Arrange
    documented = dict(
        line.split("=", 1)
        for line in ENV_EXAMPLE.read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    environment = compose["services"]["demo-postgres"]["environment"]

    # Assert: the template cannot drift from what compose actually defaults to.
    for variable in (
        "DEMO_POSTGRES_DB",
        "DEMO_POSTGRES_SUPERUSER",
        "DEMO_POSTGRES_SUPERUSER_PASSWORD",
        "DEMO_APP_DB_USER",
        "DEMO_APP_DB_PASSWORD",
    ):
        compose_value = next(
            _default_of(value)
            for value in environment.values()
            if _variable_of(value) == variable
        )
        assert documented[variable] == compose_value, variable


def _platform_compose_files() -> list[Path]:
    """Compose files elsewhere in the repository, if any exist yet."""
    skip = {"node_modules", ".venv", ".git", "dist", "htmlcov"}
    return [
        path
        for path in REPO_ROOT.glob("**/docker-compose*.y*ml")
        if DEMO_DIR not in path.parents
        and path != COMPOSE_FILE
        and not skip & set(path.parts)
    ]


def test_no_platform_compose_file_shares_the_demo_database(
    compose: dict[str, Any],
) -> None:
    """Holds now, and keeps holding once tasks 2 and 3 add the platform stack.

    The platform's Postgres is not task 4's to build, so this asserts the
    invariant against whatever exists: if a platform compose file appears and
    reuses the demo's container, volume, port or credentials, this fails.
    """
    # Arrange
    demo_postgres = compose["services"]["demo-postgres"]
    demo_identity = {
        demo_postgres["container_name"],
        compose["volumes"]["demo-postgres-data"]["name"],
        *(_default_of(port) for port in _host_ports(demo_postgres)),
        *(
            _default_of(value)
            for key, value in demo_postgres["environment"].items()
            if key.startswith("POSTGRES_")
        ),
    }

    # Act / Assert
    for path in _platform_compose_files():
        text = path.read_text()
        for token in demo_identity:
            assert token not in text, f"{path} reuses the demo-app value {token!r}"
