"""Telemetry helpers shared by the tracing tests.

The tracer provider is process-global and ``set_tracer_provider`` takes
effect once, so any suite that wants to collect spans has to force it. That
was private to test_trace_propagation.py until a second suite needed it.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.util._once import Once

# How long a forwarded connection may sit idle before its thread gives up.
# Long enough never to fire inside a test, short enough that a leaked thread
# does not outlive the run.
FORWARDER_TIMEOUT_SECONDS = 10.0
FORWARDER_CHUNK_BYTES = 65536
# How often the accept loop checks whether it has been asked to stop.
ACCEPT_POLL_SECONDS = 0.05


def force_tracer_provider(provider: TracerProvider) -> None:
    """Install ``provider`` globally even though one is already set.

    Test-only. Without it, whichever test configured telemetry first owns the
    global provider and later suites collect no spans at all.
    """
    trace_api._TRACER_PROVIDER_SET_ONCE = Once()
    trace_api._TRACER_PROVIDER = None
    trace_api.set_tracer_provider(provider)


def _pump(source: socket.socket, sink: socket.socket) -> None:
    try:
        while True:
            chunk = source.recv(FORWARDER_CHUNK_BYTES)
            if not chunk:
                break
            sink.sendall(chunk)
    except OSError:
        pass
    finally:
        for side in (source, sink):
            try:
                side.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@contextmanager
def tcp_forwarder(upstream: tuple[str, int]) -> Iterator[tuple[str, int]]:
    """A transparent TCP proxy in front of ``upstream``, as Toxiproxy is.

    Stands in for a Toxiproxy proxy carrying no toxic: bytes in, same bytes
    out, a different address to dial. That is the whole of what "with a proxy
    in path" means when no experiment is running, and it is what makes the
    comparison in test_peer_attribution.py an honest one -- the only
    difference between the two runs is the address, which is exactly the
    difference that must not reach a span.
    """
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    # Closing a socket blocked in accept() does not reliably wake it on
    # Linux, so the loop polls instead and teardown stays prompt.
    listener.settimeout(ACCEPT_POLL_SECONDS)
    address = listener.getsockname()
    connections: list[socket.socket] = []
    stopping = threading.Event()

    def serve() -> None:
        while not stopping.is_set():
            try:
                client, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                server = socket.create_connection(upstream)
            except OSError:
                client.close()
                continue
            connections.extend((client, server))
            for source, sink in ((client, server), (server, client)):
                source.settimeout(FORWARDER_TIMEOUT_SECONDS)
                threading.Thread(
                    target=_pump, args=(source, sink), daemon=True
                ).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield address
    finally:
        stopping.set()
        listener.close()
        for connection in connections:
            try:
                connection.close()
            except OSError:
                pass
        thread.join(timeout=FORWARDER_TIMEOUT_SECONDS)
