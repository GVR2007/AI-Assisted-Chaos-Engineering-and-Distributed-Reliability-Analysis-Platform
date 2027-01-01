"""Issue #7: `make demo-up` must not publish the demo to the LAN.

Verified on the reporting machine: none of the six published ports carried a
host_ip, so every one bound 0.0.0.0 and [::] -- reachable from the LAN and
the tailnet, and past ufw, because Docker publishes below it. The database
logged all three services in as the image's bootstrap superuser, whose
password is committed here, and the cache had no requirepass at all.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from compose_support import published_ports, without_comments

DEMO_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"
DB_DIR = DEMO_DIR / "db"

LOOPBACK = "127.0.0.1"

# Privileges the application role must never hold on the demo database.
SUPERUSER_GRANTS = ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text())


def test_the_parser_reads_a_host_ip_when_one_is_present() -> None:
    """The helper itself, since the old one misparsed an ip-prefixed value."""
    service = {"ports": ["127.0.0.1:${DEMO_GATEWAY_PORT:-18080}:8000"]}

    assert published_ports(service) == [("127.0.0.1", "${DEMO_GATEWAY_PORT:-18080}")]


def test_the_parser_reports_no_host_ip_when_one_is_absent() -> None:
    assert published_ports({"ports": ["18080:8000"]}) == [("", "18080")]


def test_every_published_port_binds_the_loopback_interface(
    compose: dict[str, Any],
) -> None:
    """The finding itself: six ports on 0.0.0.0 and [::]."""
    # Act
    exposed = {
        name: host_ip
        for name, service in compose["services"].items()
        for host_ip, _port in published_ports(service)
        if LOOPBACK not in host_ip
    }

    # Assert
    assert exposed == {}, f"these services publish beyond loopback: {exposed}"


def test_the_bind_address_is_configurable_but_defaults_to_loopback(
    compose: dict[str, Any],
) -> None:
    """An operator can widen it deliberately; nobody does so by accident."""
    # Arrange
    bindings = {
        host_ip
        for service in compose["services"].values()
        for host_ip, _port in published_ports(service)
    }

    # Assert: one variable governs all six, and its default is loopback.
    assert len(bindings) == 1
    binding = bindings.pop()
    assert binding.endswith(f":-{LOOPBACK}}}"), binding


def _init_scripts() -> str:
    """The executable content of db/, with comment prose removed.

    The comments explain *why* the bootstrap superuser is kept away from
    the services, so scanning them for the word would always match.
    """
    return without_comments(
        "\n".join(
            path.read_text() for path in sorted(DB_DIR.iterdir()) if path.is_file()
        )
    )


def test_the_application_role_is_created_rather_than_assumed() -> None:
    """Before the fix db/ created no role, so services were the superuser."""
    assert "CREATE ROLE" in _init_scripts()


def test_the_application_role_is_granted_no_superuser_privilege() -> None:
    # Arrange
    scripts = _init_scripts().upper()

    # Assert
    for privilege in SUPERUSER_GRANTS:
        assert privilege not in scripts, f"the app role must not be {privilege}"


def test_the_application_role_cannot_create_objects_in_the_schema() -> None:
    """Least privilege: read and write rows, never change the schema."""
    scripts = _init_scripts().upper()

    assert "REVOKE" in scripts
    assert "GRANT CREATE" not in scripts


def test_the_services_log_in_as_the_application_role_not_the_bootstrap_user(
    compose: dict[str, Any],
) -> None:
    # Arrange
    server = compose["services"]["demo-postgres"]["environment"]

    # Assert: the bootstrap superuser and the application role are different
    # variables, so no service can be handed the superuser by default.
    for name in ("orders", "inventory", "payments"):
        client = compose["services"][name]["environment"]
        assert client["DEMO_POSTGRES_USER"] != server["POSTGRES_USER"]
        assert client["DEMO_POSTGRES_PASSWORD"] != server["POSTGRES_PASSWORD"]


def test_the_cache_requires_a_password(compose: dict[str, Any]) -> None:
    """An unauthenticated cache can be emptied, or have payments injected."""
    # Arrange
    command = " ".join(str(part) for part in compose["services"]["demo-redis"]["command"])

    # Assert
    assert "--requirepass" in command


def test_every_service_that_uses_the_cache_is_given_its_password(
    compose: dict[str, Any],
) -> None:
    for name in ("orders", "inventory", "payments"):
        environment = compose["services"][name]["environment"]
        assert "DEMO_REDIS_PASSWORD" in environment
