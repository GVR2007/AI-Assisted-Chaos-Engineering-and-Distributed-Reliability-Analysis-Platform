"""Task 13 acceptance: the backend has no Docker socket mounted.

Design section 9: "The backend never mounts the Docker socket. All Docker
access goes through a socket proxy." Task 44 owns the proxy and its
allowlist; task 13 consumes it and asserts only this.

No platform compose file exists yet, so a test that merely looped over the
repository's compose files would pass by looping zero times -- the defect
filed as #14. The check is therefore a function, exercised against crafted
violations that are always present, and then applied to whatever exists.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRECTORIES = frozenset({"node_modules", ".venv", ".git", "dist", "htmlcov"})
COMPOSE_GLOB = "**/*compose*.y*ml"

#: Every spelling of the socket that grants a container the daemon.
SOCKET_PATHS = ("/var/run/docker.sock", "/run/docker.sock", "docker.sock")

#: Services that are the platform itself, rather than the demo application or
#: the proxy that is *supposed* to hold the socket.
PROXY_SERVICE_MARKERS = ("docker-proxy", "socket-proxy", "docker-socket-proxy")


def mounts_the_socket(service: dict[str, Any]) -> bool:
    """Whether this service is given the Docker socket, however spelled."""
    for volume in service.get("volumes", []) or []:
        text = volume if isinstance(volume, str) else str(volume.get("source", ""))
        if any(path in text for path in SOCKET_PATHS):
            return True
    return False


def socket_mounting_services(compose: dict[str, Any]) -> dict[str, str]:
    """Every service in this file that mounts the socket, and how."""
    found: dict[str, str] = {}
    for name, service in (compose.get("services") or {}).items():
        if mounts_the_socket(service or {}):
            found[name] = str((service or {}).get("volumes"))
    return found


def is_the_proxy(name: str) -> bool:
    """The proxy is the one component allowed to hold the socket."""
    return any(marker in name for marker in PROXY_SERVICE_MARKERS)


def compose_files() -> list[Path]:
    return sorted(
        path
        for path in REPO_ROOT.glob(COMPOSE_GLOB)
        if not SKIP_DIRECTORIES & set(path.parts)
    )


# --------------------------------------------------------------------------
# The check bites.
# --------------------------------------------------------------------------


BACKEND_WITH_THE_SOCKET = """
services:
  backend:
    image: chaos-platform
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
"""

BACKEND_WITH_THE_SHORT_PATH = """
services:
  backend:
    image: chaos-platform
    volumes:
      - /run/docker.sock:/run/docker.sock
"""

BACKEND_WITH_A_LONG_FORM_MOUNT = """
services:
  backend:
    image: chaos-platform
    volumes:
      - type: bind
        source: /var/run/docker.sock
        target: /var/run/docker.sock
"""

BACKEND_WITHOUT_THE_SOCKET = """
services:
  backend:
    image: chaos-platform
    volumes:
      - ./config:/etc/chaos:ro
"""


@pytest.mark.parametrize(
    "document",
    [
        BACKEND_WITH_THE_SOCKET,
        BACKEND_WITH_THE_SHORT_PATH,
        BACKEND_WITH_A_LONG_FORM_MOUNT,
    ],
)
def test_a_socket_mount_is_detected_however_it_is_written(document: str) -> None:
    """Short string form, long form, and both socket paths."""
    found = socket_mounting_services(yaml.safe_load(document))

    assert "backend" in found


def test_a_service_without_the_socket_is_not_flagged() -> None:
    """The check has to be able to pass, or it says nothing when it does."""
    assert socket_mounting_services(yaml.safe_load(BACKEND_WITHOUT_THE_SOCKET)) == {}


def test_the_proxy_is_the_one_service_allowed_to_hold_the_socket() -> None:
    assert is_the_proxy("docker-proxy") is True
    assert is_the_proxy("chaos-socket-proxy") is True
    assert is_the_proxy("backend") is False
    assert is_the_proxy("chaos-platform-api") is False


# --------------------------------------------------------------------------
# Applied to the repository as it stands.
# --------------------------------------------------------------------------


def test_no_service_in_the_repository_mounts_the_socket_except_a_proxy() -> None:
    """Holds now, and keeps holding once the platform stack is added.

    This one can still run over few files today -- the checker it calls is
    proven to bite by the crafted cases above, which is the part #14 was
    missing.
    """
    offenders: dict[str, str] = {}
    for path in compose_files():
        compose = yaml.safe_load(path.read_text()) or {}
        for name, volumes in socket_mounting_services(compose).items():
            if not is_the_proxy(name):
                offenders[f"{path.name}:{name}"] = volumes

    assert offenders == {}, f"these mount the Docker socket: {offenders}"


def test_the_repository_has_compose_files_to_check() -> None:
    """Guards the guard: zero files would make the test above vacuous."""
    assert compose_files(), "no compose file was found to check"


def test_nothing_in_the_backend_source_opens_the_socket_directly() -> None:
    """The transport reaches the proxy's socket, never the daemon's.

    A default pointing at /var/run/docker.sock would make the allowlist
    optional: any code that forgot to go through the proxy would still work,
    and the guarantee would hold only by habit.
    """
    from chaos_platform.adapters.socket_transport import DEFAULT_SOCKET_PATH

    assert "docker-proxy" in DEFAULT_SOCKET_PATH
    assert DEFAULT_SOCKET_PATH not in SOCKET_PATHS
