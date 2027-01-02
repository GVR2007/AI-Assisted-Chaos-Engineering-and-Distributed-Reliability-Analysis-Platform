"""Speaking HTTP to the Docker daemon over its unix socket.

This is the only thing in the platform that touches the socket, and it is
reached only through :class:`~chaos_platform.control.DockerSocketProxy`, so
every request has already been checked against the proxy's allowlist before
it arrives here. Design section 9: the backend never mounts the socket
itself -- in deployment this talks to the proxy container, and the path is
configuration rather than a constant.

Standard library only. ``docker-py`` would pull in a client that can create
and exec containers, which is precisely what the proxy exists to prevent
being reachable; keeping the transport this small means the allowlist is the
whole of the policy.
"""

from __future__ import annotations

import http.client
import json
import socket
from typing import Any, Final

#: Where the proxy presents the Docker API. An operator overrides it; there
#: is no fallback to the real socket, because a silent fall-through to the
#: unproxied daemon would defeat the allowlist.
DEFAULT_SOCKET_PATH: Final = "/var/run/docker-proxy.sock"
DEFAULT_TIMEOUT_SECONDS: Final = 10.0

#: Docker answers 204 with no body for several of the operations used here.
NO_CONTENT: Final = 204
BAD_REQUEST: Final = 400


class DockerTransportError(RuntimeError):
    """The daemon could not be reached, or answered with an error."""

    def __init__(self, method: str, path: str, status: int | None, detail: str) -> None:
        super().__init__(f"{method} {path} failed: {detail}")
        self.method = method
        self.path = path
        self.status = status
        self.detail = detail


class _UnixSocketConnection(http.client.HTTPConnection):
    """An HTTPConnection whose socket is a unix domain socket."""

    def __init__(self, socket_path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        connection.connect(self._socket_path)
        self.sock = connection


class UnixSocketForwarder:
    """A :data:`~chaos_platform.control.docker_proxy.Forwarder` over a socket.

    Returns the decoded JSON body, or ``None`` for a 204. Raises on any
    status the daemon reports as an error, so a caller never mistakes a
    refusal for a successful no-op.
    """

    def __init__(
        self,
        socket_path: str = DEFAULT_SOCKET_PATH,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._socket_path = socket_path
        self._timeout = timeout_seconds

    @property
    def socket_path(self) -> str:
        return self._socket_path

    def __call__(self, method: str, path: str, body: bytes | None = None) -> Any:
        connection = _UnixSocketConnection(self._socket_path, self._timeout)
        headers = {"Content-Type": "application/json"} if body else {}
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            status = response.status
        except OSError as error:
            raise DockerTransportError(
                method, path, None, f"cannot reach {self._socket_path}: {error}"
            ) from error
        finally:
            connection.close()

        if status >= BAD_REQUEST:
            raise DockerTransportError(
                method, path, status, _message_of(payload, status)
            )
        if status == NO_CONTENT or not payload:
            return None
        try:
            return json.loads(payload)
        except ValueError:
            return payload.decode(errors="replace")


def _message_of(payload: bytes, status: int) -> str:
    """Docker's own error message, when it sent one."""
    try:
        decoded = json.loads(payload)
    except ValueError:
        return f"HTTP {status}"
    if isinstance(decoded, dict) and "message" in decoded:
        return f"HTTP {status}: {decoded['message']}"
    return f"HTTP {status}"
