"""Task 13 acceptance: terminate and restore a real container, health returns.

Against a real Docker daemon, because the thing being proved is that the
adapter's idea of "restart policy intact" matches Docker's. A fake cannot
show that: it would agree with whatever the adapter believes.

The container is named for a demo service so the adapter's own allowlist
admits it, and the fixture refuses to run if that name is already taken --
hijacking a running demo stack to test against would be worse than skipping.

Skipped when Docker is unreachable, and refused rather than skipped unless
the opt-out is set, following the backend's existing convention for tests
that need infrastructure: a suite that quietly skips its only integration
test reports green while proving nothing.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator

import pytest

from chaos_platform.adapters import (
    DockerAdapter,
    UnixSocketForwarder,
)
from chaos_platform.adapters.docker import ORIGINAL_RESTART_POLICY
from chaos_platform.control import DockerSocketProxy
from chaos_platform.db.enums import FaultKind
from chaos_platform.faults import severity_parameters

#: A demo-app name, so the adapter's allowlist admits it.
CONTAINER = "chaos-demo-orders"
IMAGE = "python:3.12-slim"
#: Test-only: in deployment the transport reaches the proxy's socket. The
#: proxy's allowlist is still in the path here -- every call goes through
#: DockerSocketProxy -- so what is bypassed is only the separate container.
DAEMON_SOCKET = "/var/run/docker.sock"
SKIP_OPT_OUT_ENV = "CHAOS_ALLOW_SKIPPING_DOCKER_TESTS"

READY_TIMEOUT_SECONDS = 30.0
RECOVERY_TIMEOUT_SECONDS = 45.0
POLL_SECONDS = 0.25

HEALTH_SERVER = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def do_GET(self):
        body = b"ok" if self.path == "/healthz" else b""
        self.send_response(200 if self.path == "/healthz" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
"""


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check, timeout=120
    )


def _unavailable_reason() -> str | None:
    try:
        _docker("version", "--format", "{{.Server.APIVersion}}")
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return f"the Docker daemon is not reachable ({type(e).__name__})"
    if not os.path.exists(DAEMON_SOCKET):
        return f"{DAEMON_SOCKET} does not exist"
    existing = _docker(
        "ps", "-aq", "--filter", f"name=^{CONTAINER}$", check=False
    ).stdout.strip()
    if existing:
        return (
            f"a container named {CONTAINER} already exists; this test will not"
            " take over a running demo stack"
        )
    return None


def _refuse_or_skip(message: str) -> None:
    if os.environ.get(SKIP_OPT_OUT_ENV, "").strip():
        pytest.skip(message)
    pytest.fail(
        f"{message}. Set {SKIP_OPT_OUT_ENV}=1 to skip these deliberately.",
        pytrace=False,
    )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(  # noqa: S310 - fixed loopback endpoint
            f"http://127.0.0.1:{port}/healthz", timeout=2
        ) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _wait_until(predicate, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(POLL_SECONDS)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


@pytest.fixture(scope="module")
def running_container() -> Iterator[int]:
    """A demo-named container with `restart: unless-stopped`, serving health."""
    reason = _unavailable_reason()
    if reason is not None:
        _refuse_or_skip(reason)

    port = _free_port()
    _docker(
        "run", "-d",
        "--name", CONTAINER,
        "--restart", "unless-stopped",
        "-p", f"127.0.0.1:{port}:8000",
        "--entrypoint", "python",
        IMAGE, "-c", HEALTH_SERVER,
    )
    try:
        _wait_until(lambda: _healthy(port), READY_TIMEOUT_SECONDS, "the first start")
        yield port
    finally:
        _docker("rm", "-f", CONTAINER, check=False)


@pytest.fixture
def adapter() -> DockerAdapter:
    """The adapter, with the proxy's allowlist in the path."""
    return DockerAdapter(DockerSocketProxy(UnixSocketForwarder(DAEMON_SOCKET, 10.0)))


def _inspect() -> dict:
    raw = _docker("inspect", CONTAINER).stdout
    return json.loads(raw)[0]


def _restart_policy() -> str:
    return str(_inspect()["HostConfig"]["RestartPolicy"]["Name"])


def _is_running() -> bool:
    return bool(_inspect()["State"]["Running"])


def _is_paused() -> bool:
    return bool(_inspect()["State"]["Paused"])


# --------------------------------------------------------------------------
# Severity 3: SIGTERM, restart policy intact -- the supervisor brings it back.
# --------------------------------------------------------------------------


def test_terminating_at_severity_three_lets_the_supervisor_restart_it(
    running_container: int, adapter: DockerAdapter
) -> None:
    # Arrange
    port = running_container
    assert _healthy(port)
    assert _restart_policy() == "unless-stopped"

    # Act
    injection = adapter.inject(
        CONTAINER,
        FaultKind.SERVICE_TERMINATION,
        severity_parameters(FaultKind.SERVICE_TERMINATION, 3),
    )

    # Assert: the policy was untouched, and health comes back on its own.
    assert injection.restore_state[ORIGINAL_RESTART_POLICY] == "unless-stopped"
    assert _restart_policy() == "unless-stopped"
    _wait_until(
        lambda: _healthy(port), RECOVERY_TIMEOUT_SECONDS, "health to return"
    )
    adapter.restore(injection)
    assert _healthy(port)


# --------------------------------------------------------------------------
# Severity 5: restart suspended, SIGKILL -- it stays down until restored.
# --------------------------------------------------------------------------


def test_terminating_at_severity_five_keeps_it_down_until_restored(
    running_container: int, adapter: DockerAdapter
) -> None:
    # Arrange
    port = running_container
    _wait_until(lambda: _healthy(port), RECOVERY_TIMEOUT_SECONDS, "a healthy start")

    # Act
    injection = adapter.inject(
        CONTAINER,
        FaultKind.SERVICE_TERMINATION,
        severity_parameters(FaultKind.SERVICE_TERMINATION, 5),
    )

    # Assert: suspended and down. This is the half a fake cannot prove --
    # that Docker agrees "no" means it will not bring the container back.
    assert _restart_policy() == "no"
    _wait_until(lambda: not _is_running(), RECOVERY_TIMEOUT_SECONDS, "it to stop")
    time.sleep(2)
    assert not _is_running(), "a suspended restart policy let it come back"

    # Act: restore.
    adapter.restore(injection)

    # Assert: the original policy is back and health returns.
    assert _restart_policy() == "unless-stopped"
    _wait_until(
        lambda: _healthy(port), RECOVERY_TIMEOUT_SECONDS, "health after restore"
    )


# --------------------------------------------------------------------------
# Temporary unavailability: paused, then unpaused.
# --------------------------------------------------------------------------


def test_pausing_makes_it_unavailable_and_restoring_brings_it_back(
    running_container: int, adapter: DockerAdapter
) -> None:
    # Arrange
    port = running_container
    _wait_until(lambda: _healthy(port), RECOVERY_TIMEOUT_SECONDS, "a healthy start")

    # Act
    injection = adapter.inject(
        CONTAINER,
        FaultKind.TEMPORARY_UNAVAILABILITY,
        severity_parameters(FaultKind.TEMPORARY_UNAVAILABILITY, 3),
    )

    # Assert: paused, and health stops answering -- degraded, not destroyed.
    assert _is_paused()
    _wait_until(lambda: not _healthy(port), 15.0, "health to stop answering")

    # Act
    adapter.restore(injection)

    # Assert
    assert not _is_paused()
    _wait_until(lambda: _healthy(port), RECOVERY_TIMEOUT_SECONDS, "health to return")


# --------------------------------------------------------------------------
# The proxy is genuinely in the path, against the real daemon.
# --------------------------------------------------------------------------


def test_the_proxy_refuses_exec_against_the_real_daemon(
    running_container: int, adapter: DockerAdapter
) -> None:
    """The guarantee that matters: not that the adapter does not ask for
    exec, but that asking would be refused before the socket is touched."""
    from chaos_platform.control.docker_proxy import DockerOperationRefused

    proxy = DockerSocketProxy(UnixSocketForwarder(DAEMON_SOCKET, 10.0))

    with pytest.raises(DockerOperationRefused):
        proxy.request("POST", f"/containers/{CONTAINER}/exec")
    with pytest.raises(DockerOperationRefused):
        proxy.request("POST", "/containers/create", b'{"Image": "alpine"}')
