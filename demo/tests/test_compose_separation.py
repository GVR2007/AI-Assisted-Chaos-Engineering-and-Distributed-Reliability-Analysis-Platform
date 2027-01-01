"""Issue #14: prove the demo/platform separation is enforced, not just stated.

Design section 9 forbids the demo-app database and the platform's database
sharing a network. The original test expressed that as a loop over every
platform compose file in the repository -- and no platform compose file
exists yet, so the loop ran zero times and passed. Mutation confirmed it:
a platform file joining `chaos-demo-net` with its database on it, one reusing
`container_name: chaos-demo-postgres`, and a demo gateway given the Docker
socket, `privileged: true` and `user: root` all left 12 of 12 tests green.

So the checks here are *functions*, exercised against crafted violations that
are always present, and then applied to whatever real files exist. A check
that cannot be shown to fail is not a check.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from compose_support import default_of, host_ports

DEMO_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DEMO_DIR.parent
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"

SKIP_DIRECTORIES = frozenset({"node_modules", ".venv", ".git", "dist", "htmlcov"})
# Anything whose name contains "compose". The original glob was
# `docker-compose*.y*ml`, which misses `compose.yaml` and `compose.yml` --
# both valid to Compose -- and also any prefixed name such as
# `platform-compose.yml`. A prefix-anchored glob was found to miss exactly
# that while this file was being written.
COMPOSE_GLOBS = ("**/*compose*.y*ml",)

# Keys that hand a container authority over its host or its neighbours.
ESCALATING_KEYS = ("privileged", "cap_add", "network_mode", "pid", "ipc", "userns_mode")
DOCKER_SOCKET = "/var/run/docker.sock"
ROOT_USERS = frozenset({"root", "0", "0:0"})


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text())


# --------------------------------------------------------------------------
# The checks, as functions.
# --------------------------------------------------------------------------


def demo_identity(compose: dict[str, Any]) -> set[str]:
    """Every name the demo owns and no platform stack may reuse.

    The network name was missing from the original set, which is exactly what
    let a platform file join `chaos-demo-net` undetected.
    """
    identity = {
        compose["name"],
        *(network["name"] for network in compose.get("networks", {}).values()),
        *(volume["name"] for volume in compose.get("volumes", {}).values()),
    }
    for service in compose["services"].values():
        if "container_name" in service:
            identity.add(service["container_name"])
        identity.update(default_of(port) for port in host_ports(service))
        for key, value in service.get("environment", {}).items():
            if key.startswith(("POSTGRES_", "DEMO_APP_DB_", "DEMO_REDIS_PASSWORD")):
                identity.add(default_of(value))
    return {token for token in identity if token}


def reused_identity(text: str, identity: set[str]) -> set[str]:
    """Which of the demo's own names appear in another stack's compose file."""
    return {token for token in identity if token in text}


def privilege_escalations(compose: dict[str, Any]) -> dict[str, list[str]]:
    """Per service, the ways it reaches past its own container."""
    findings: dict[str, list[str]] = {}
    for name, service in compose["services"].items():
        reasons = [key for key in ESCALATING_KEYS if key in service]
        if str(service.get("user", "")) in ROOT_USERS and "user" in service:
            reasons.append("user")
        if any(DOCKER_SOCKET in str(volume) for volume in service.get("volumes", [])):
            reasons.append("docker-socket")
        if reasons:
            findings[name] = reasons
    return findings


def external_networks(compose: dict[str, Any]) -> list[str]:
    """Networks the file joins rather than owns."""
    return [
        name
        for name, network in (compose.get("networks") or {}).items()
        if isinstance(network, dict) and network.get("external")
    ]


def other_compose_files() -> list[Path]:
    """Compose files elsewhere in the repository, under either spelling."""
    found: set[Path] = set()
    for pattern in COMPOSE_GLOBS:
        for path in REPO_ROOT.glob(pattern):
            if (
                DEMO_DIR not in path.parents
                and path != COMPOSE_FILE
                and not SKIP_DIRECTORIES & set(path.parts)
            ):
                found.add(path)
    return sorted(found)


# --------------------------------------------------------------------------
# The checks bite. Each fixture is one of the mutations that slipped through.
# --------------------------------------------------------------------------


PLATFORM_ON_THE_DEMO_NETWORK = """
name: chaos-platform
services:
  platform-postgres:
    image: postgres:16-alpine
    networks: [demo]
networks:
  demo:
    name: chaos-demo-net
    external: true
"""

PLATFORM_REUSING_THE_CONTAINER_NAME = """
name: chaos-platform
services:
  platform-postgres:
    image: postgres:16-alpine
    container_name: chaos-demo-postgres
"""

PLATFORM_REUSING_THE_HOST_PORT = """
name: chaos-platform
services:
  platform-postgres:
    image: postgres:16-alpine
    ports: ["18432:5432"]
"""

GATEWAY_WITH_THE_DOCKER_SOCKET = """
name: chaos-demo
services:
  gateway:
    image: demo
    privileged: true
    user: root
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
"""


def test_the_identity_set_includes_the_network_the_platform_could_join(
    compose: dict[str, Any],
) -> None:
    """The omission that let a shared network go unnoticed."""
    assert "chaos-demo-net" in demo_identity(compose)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PLATFORM_ON_THE_DEMO_NETWORK, "chaos-demo-net"),
        (PLATFORM_REUSING_THE_CONTAINER_NAME, "chaos-demo-postgres"),
        (PLATFORM_REUSING_THE_HOST_PORT, "18432"),
    ],
)
def test_a_platform_file_reusing_a_demo_name_is_detected(
    compose: dict[str, Any], text: str, expected: str
) -> None:
    # Act
    reused = reused_identity(text, demo_identity(compose))

    # Assert
    assert expected in reused


def test_an_unrelated_platform_file_is_not_flagged(compose: dict[str, Any]) -> None:
    """The check has to be able to pass, or it says nothing when it does."""
    # Arrange
    innocent = """
name: chaos-platform
services:
  platform-postgres:
    image: postgres:16-alpine
    container_name: chaos-platform-postgres
    ports: ["15432:5432"]
networks:
  platform:
    name: chaos-platform-net
"""

    # Act / Assert
    assert reused_identity(innocent, demo_identity(compose)) == set()


def test_privilege_escalation_is_detected_when_present() -> None:
    # Act
    findings = privilege_escalations(yaml.safe_load(GATEWAY_WITH_THE_DOCKER_SOCKET))

    # Assert
    assert set(findings["gateway"]) == {"privileged", "user", "docker-socket"}


def test_an_external_network_is_detected_when_present() -> None:
    assert external_networks(yaml.safe_load(PLATFORM_ON_THE_DEMO_NETWORK)) == ["demo"]


def test_the_glob_finds_every_name_compose_accepts(tmp_path: Path) -> None:
    """Every spelling a platform stack might plausibly be filed under."""
    # Arrange
    names = {
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yaml",
        "compose.yml",
        "platform-compose.yml",
        "docker-compose.prod.yml",
    }
    for name in names:
        (tmp_path / name).write_text("services: {}\n")
    (tmp_path / "unrelated.yml").write_text("services: {}\n")

    # Act
    found = {
        path.name
        for pattern in COMPOSE_GLOBS
        for path in tmp_path.glob(pattern.removeprefix("**/"))
    }

    # Assert
    assert found == names


# --------------------------------------------------------------------------
# The checks applied to the repository as it stands.
# --------------------------------------------------------------------------


def test_the_demo_owns_its_network_and_joins_nobody_elses(
    compose: dict[str, Any],
) -> None:
    # Assert: exactly one network, declared here, not joined from elsewhere.
    assert list(compose["networks"]) == ["demo"]
    assert external_networks(compose) == []


def test_every_demo_service_is_only_on_the_demo_network(
    compose: dict[str, Any],
) -> None:
    for name, service in compose["services"].items():
        assert service.get("networks") == ["demo"], name


def test_no_demo_service_reaches_past_its_own_container(
    compose: dict[str, Any],
) -> None:
    """Section 9: nothing in the demo may touch the host or the platform."""
    assert privilege_escalations(compose) == {}


def test_no_other_compose_file_in_the_repository_reuses_a_demo_name(
    compose: dict[str, Any],
) -> None:
    """Holds once tasks 5 and 44 add the platform stack.

    This one can still run over zero files today -- but the checker it calls
    is proven to bite by the crafted cases above, which is the part that was
    missing.
    """
    identity = demo_identity(compose)
    for path in other_compose_files():
        reused = reused_identity(path.read_text(), identity)
        assert reused == set(), f"{path} reuses demo-app names {sorted(reused)}"
