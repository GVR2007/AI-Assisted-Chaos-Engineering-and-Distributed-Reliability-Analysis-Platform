"""The unix-socket transport, against a real unix socket.

A mocked http.client would test the mock. This runs an actual
``UnixStreamServer`` speaking HTTP, so the connection, the request framing,
the 204-with-no-body case and the error paths are exercised the way the
Docker daemon exercises them.
"""

from __future__ import annotations

import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Iterator

import pytest

from chaos_platform.adapters.socket_transport import (
    DEFAULT_SOCKET_PATH,
    DockerTransportError,
    UnixSocketForwarder,
)


class _Handler(BaseHTTPRequestHandler):
    """Answers from the script the test installed on the server."""

    protocol_version = "HTTP/1.1"

    def _respond(self) -> None:
        status, payload = self.server.script(  # type: ignore[attr-defined]
            self.command, self.path, self._body()
        )
        self.server.seen.append((self.command, self.path))  # type: ignore[attr-defined]
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        if status == 204 or not body:
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes | None:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else None

    do_GET = _respond
    do_POST = _respond

    def log_message(self, *_args: object) -> None:
        """Keep the test output clean."""


class _UnixHttpServer(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(self, path: str, script: Any) -> None:
        super().__init__(path, _Handler)
        self.script = script
        self.seen: list[tuple[str, str]] = []


@pytest.fixture
def serve(tmp_path: Path) -> Iterator[Any]:
    """Start a unix-socket HTTP server answering from ``script``."""
    servers: list[_UnixHttpServer] = []

    def start(script: Any) -> tuple[UnixSocketForwarder, _UnixHttpServer]:
        path = str(tmp_path / f"docker-{len(servers)}.sock")
        server = _UnixHttpServer(path, script)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return UnixSocketForwarder(path, timeout_seconds=5.0), server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_json_body_is_decoded(serve) -> None:
    forward, _ = serve(lambda method, path, body: (200, {"State": {"Running": True}}))

    answer = forward("GET", "/containers/chaos-demo-orders/json")

    assert answer == {"State": {"Running": True}}


def test_the_method_and_path_reach_the_server(serve) -> None:
    forward, server = serve(lambda method, path, body: (200, {}))

    forward("POST", "/containers/chaos-demo-orders/kill?signal=SIGTERM")

    assert server.seen == [
        ("POST", "/containers/chaos-demo-orders/kill?signal=SIGTERM")
    ]


def test_a_request_body_reaches_the_server(serve) -> None:
    received: list[bytes | None] = []

    def script(method: str, path: str, body: bytes | None):
        received.append(body)
        return 200, {}

    forward, _ = serve(script)
    payload = json.dumps({"RestartPolicy": {"Name": "no"}}).encode()

    forward("POST", "/containers/chaos-demo-orders/update", payload)

    assert received == [payload]


def test_a_204_with_no_body_is_not_an_error(serve) -> None:
    """Docker answers 204 for pause, unpause, kill and start."""
    forward, _ = serve(lambda method, path, body: (204, b""))

    assert forward("POST", "/containers/chaos-demo-orders/pause") is None


@pytest.mark.parametrize("status", [400, 404, 409, 500])
def test_an_error_status_is_raised_not_returned(serve, status: int) -> None:
    """A caller must never mistake a refusal for a successful no-op."""
    forward, _ = serve(
        lambda method, path, body: (status, {"message": "No such container"})
    )

    with pytest.raises(DockerTransportError) as caught:
        forward("POST", "/containers/nope/pause")

    assert caught.value.status == status
    assert "No such container" in caught.value.detail


def test_an_error_without_a_json_body_still_raises(serve) -> None:
    forward, _ = serve(lambda method, path, body: (500, b"<html>oops</html>"))

    with pytest.raises(DockerTransportError) as caught:
        forward("GET", "/containers/json")

    assert caught.value.status == 500


def test_a_non_json_success_body_is_returned_as_text(serve) -> None:
    forward, _ = serve(lambda method, path, body: (200, b"plain"))

    assert forward("GET", "/_ping") == "plain"


def test_an_unreachable_socket_is_reported_with_its_path(tmp_path: Path) -> None:
    """The commonest misconfiguration: the proxy is not running."""
    missing = str(tmp_path / "absent.sock")
    forward = UnixSocketForwarder(missing, timeout_seconds=1.0)

    with pytest.raises(DockerTransportError) as caught:
        forward("GET", "/_ping")

    assert missing in caught.value.detail
    assert caught.value.status is None


def test_the_default_socket_is_the_proxy_not_the_daemon() -> None:
    """A default pointing at the real socket would make the allowlist
    optional: code that forgot the proxy would still work."""
    assert DEFAULT_SOCKET_PATH == "/var/run/docker-proxy.sock"
