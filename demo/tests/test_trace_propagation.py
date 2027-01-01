"""Issue #9: one request, one trace -- task 4's acceptance criterion.

Six trace mutations survived the original 146-test suite, including removing
the HTTPX instrumentor entirely. The reason matters, because it defeats the
obvious test as well:

    ``httpx.ASGITransport`` runs the callee in the *same asyncio context* as
    the caller, so OpenTelemetry's contextvar still holds the caller's span.
    The callee's server span therefore inherits the right parent whether or
    not a ``traceparent`` header was ever sent. An in-process span-count
    assertion reports one clean trace across three services with propagation
    completely broken.

Verified: with ``HTTPXClientInstrumentor().instrument()`` removed, eleven
spans still shared one trace id.

A second trap sits behind the first: the instrumentor patches
``httpx.AsyncHTTPTransport.handle_async_request``, the *real network*
transport. ``MockTransport`` and ``ASGITransport`` never reach it, so no
in-process test can observe the header a real client would send.

So propagation is tested three ways, none of which an in-process span count
can fake: the instrumentors are asserted to have patched the real transport,
one hop runs over an actual loopback socket, and the callee is replayed with
the ambient context cleared so the carrier is its only way into the trace.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.util._once import Once

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import (
    OrderRepository,
    PaymentRepository,
    StockRepository,
)
from demo_app.clients.redis_cache import StockCache
from demo_app.clients.redis_stream import PaymentsConsumer, PaymentsPublisher
from demo_app.entrypoint import install_client_instrumentors, install_server_instrumentor
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_POSTGRES,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
    PAYMENTS_TO_POSTGRES,
)
from demo_app.services import gateway, inventory, orders
from demo_app.services.payments import make_recorder
from demo_app.telemetry import inject_trace_context
from fakes import FakePool, FakeRedis

CHECKOUT = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
TRACEPARENT = "traceparent"


def _force_tracer_provider(provider: TracerProvider) -> None:
    """Install ``provider`` globally even though one is already set.

    Test-only. ``set_tracer_provider`` takes effect once per process, so
    whichever test configured telemetry first would otherwise own the global
    provider and this suite would collect no spans at all.
    """
    trace_api._TRACER_PROVIDER_SET_ONCE = Once()
    trace_api._TRACER_PROVIDER = None
    trace_api.set_tracer_provider(provider)


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """A real SDK provider whose spans are collected in memory."""
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _force_tracer_provider(provider)

    # After the provider, so the instrumentors bind tracers from it.
    HTTPXClientInstrumentor().uninstrument()
    install_client_instrumentors()
    yield exporter
    HTTPXClientInstrumentor().uninstrument()


@contextmanager
def detached_context() -> Iterator[None]:
    """Run with no ambient OpenTelemetry context.

    This is what an in-process ASGI call never gives you, and what a real
    network hop always does: the only way into the trace is the carrier.
    """
    token = otel_context.attach(otel_context.Context())
    try:
        yield
    finally:
        otel_context.detach(token)


def _trace_ids(exporter: InMemorySpanExporter) -> set[str]:
    return {
        format(span.get_span_context().trace_id, "032x")
        for span in exporter.get_finished_spans()
    }


def _capturing_client(policy, captured: list[httpx.Headers], response_json: dict):
    """An instrumented client that records the headers it actually sends."""

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers)
        return httpx.Response(201, json=response_json)

    return ResilientHttpClient(
        policy,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://peer.test"
        ),
    )


# --------------------------------------------------------------------------
# The client side. Asserted against the real transport, because that is the
# only thing the instrumentor patches.
# --------------------------------------------------------------------------


def test_the_client_instrumentors_patch_the_real_transport(spans) -> None:
    """Kills the mutations that drop an instrumentor from the install list.

    The original suite asserted a private ``_is_instrumented_by_opentelemetry``
    flag, which stays true when the client instrumentors are never installed.
    """
    # Assert: the real transport's method is a wrapper, not httpx's own.
    # wrapt keeps __name__ and __module__, so the wrapper marker is the
    # reliable signal.
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    assert HTTPXClientInstrumentor().is_instrumented_by_opentelemetry
    assert hasattr(httpx.AsyncHTTPTransport.handle_async_request, "__wrapped__")


def test_the_database_and_cache_instrumentors_are_installed(spans) -> None:
    """The hops the fakes cannot exercise, asserted where they are wired."""
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor

    assert AsyncPGInstrumentor().is_instrumented_by_opentelemetry
    assert RedisInstrumentor().is_instrumented_by_opentelemetry


async def test_a_traceparent_crosses_a_real_socket(spans) -> None:
    """One hop over an actual TCP connection, which is the only honest check.

    MockTransport and ASGITransport are not instrumented, so a header
    assertion against either of them tests nothing.
    """
    # Arrange: a throwaway HTTP server that records what it is sent.
    received: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's API
            received.append({key.lower(): value for key, value in self.headers.items()})
            body = b'{"sku": "demo-widget", "quantity": 10, "source": "redis"}'
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            """Keep the test output clean."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]

    # A default client, so the instrumented AsyncHTTPTransport is in the path.
    client = ResilientHttpClient(
        ORDERS_TO_INVENTORY, base_url=f"http://{host}:{port}"
    )
    tracer = trace_api.get_tracer("test")

    # Act
    try:
        with tracer.start_as_current_span("caller") as span:
            caller_trace_id = format(span.get_span_context().trace_id, "032x")
            await client.get_json("/stock/demo-widget")
    finally:
        await client.aclose()
        server.shutdown()
        server.server_close()

    # Assert: the callee really was handed the caller's trace.
    assert len(received) == 1
    assert TRACEPARENT in received[0], received[0]
    assert caller_trace_id in received[0][TRACEPARENT]


# --------------------------------------------------------------------------
# The server side: does the callee join the trace the header names?
# --------------------------------------------------------------------------


async def test_inventory_joins_the_trace_its_caller_put_on_the_wire(
    spans, client_factory
) -> None:
    """Replayed with the ambient context cleared, so only the header can work."""
    # Arrange: a traceparent produced by a real span, as a caller would send.
    carrier: dict[str, str] = {}
    tracer = trace_api.get_tracer("test")
    with tracer.start_as_current_span("caller") as span:
        caller_trace_id = format(span.get_span_context().trace_id, "032x")
        inject_trace_context(carrier)
    spans.clear()

    inventory_app = inventory.create_app(
        inventory.InventoryDeps(
            cache=StockCache(
                FakeRedis(values={"stock:demo-widget": "10"}), INVENTORY_TO_REDIS
            ),
            repository=StockRepository(FakePool(value=10), INVENTORY_TO_POSTGRES),
        )
    )
    install_server_instrumentor(inventory_app)

    # Act: no ambient span, only the traceparent on the request.
    with detached_context():
        reading = await client_factory(inventory_app).get(
            "/stock/demo-widget", headers={TRACEPARENT: carrier[TRACEPARENT]}
        )

    # Assert: inventory continued the caller's trace rather than starting one.
    assert reading.status_code == 200
    assert reading.json()["trace_id"] == caller_trace_id
    assert _trace_ids(spans) == {caller_trace_id}


async def test_inventory_starts_its_own_trace_without_a_traceparent(
    spans, client_factory
) -> None:
    """The control: the previous test would pass by accident without this."""
    # Arrange
    app = inventory.create_app(
        inventory.InventoryDeps(
            cache=StockCache(
                FakeRedis(values={"stock:demo-widget": "10"}), INVENTORY_TO_REDIS
            ),
            repository=StockRepository(FakePool(value=10), INVENTORY_TO_POSTGRES),
        )
    )
    install_server_instrumentor(app)

    # Act
    with detached_context():
        first = await client_factory(app).get("/stock/demo-widget")
        second = await client_factory(app).get("/stock/demo-widget")

    # Assert: two unrelated calls are two traces, so the ids are meaningful.
    assert first.json()["trace_id"] != second.json()["trace_id"]


# --------------------------------------------------------------------------
# The asynchronous hop: no headers exist, so the message is the carrier.
# --------------------------------------------------------------------------


async def test_the_published_payment_message_carries_a_traceparent(
    spans, client_factory
) -> None:
    # Arrange
    redis = FakeRedis()
    stock = {"sku": "demo-widget", "quantity": 10, "source": "redis"}
    app = orders.create_app(
        orders.OrdersDeps(
            inventory=_capturing_client(ORDERS_TO_INVENTORY, [], stock),
            repository=OrderRepository(FakePool(), ORDERS_TO_POSTGRES),
            payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
        )
    )
    install_server_instrumentor(app)

    # Act
    response = await client_factory(app).post("/orders", json=CHECKOUT)

    # Assert
    assert len(redis.stream) == 1
    _message_id, fields = redis.stream[0]
    assert TRACEPARENT in fields, fields
    assert response.json()["trace_id"] in fields[TRACEPARENT]


async def test_the_payments_consumer_joins_the_trace_that_produced_the_message(
    spans, client_factory
) -> None:
    """End to end over the async hop, with the ambient context cleared."""
    # Arrange
    redis = FakeRedis()
    stock = {"sku": "demo-widget", "quantity": 10, "source": "redis"}
    app = orders.create_app(
        orders.OrdersDeps(
            inventory=_capturing_client(ORDERS_TO_INVENTORY, [], stock),
            repository=OrderRepository(FakePool(), ORDERS_TO_POSTGRES),
            payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
        )
    )
    install_server_instrumentor(app)
    response = await client_factory(app).post("/orders", json=CHECKOUT)
    producing_trace_id = response.json()["trace_id"]

    recorded: list[tuple[str, str]] = []
    record = make_recorder(PaymentRepository(FakePool(), PAYMENTS_TO_POSTGRES))

    async def capture(request, trace_id: str) -> None:
        recorded.append((request.order_id, trace_id))
        await record(request, trace_id)

    consumer = PaymentsConsumer(redis, capture)

    # Act
    with detached_context():
        processed = await consumer.poll_once(block_ms=1)

    # Assert
    assert processed == 1
    assert recorded[0][1] == producing_trace_id


async def test_the_consumer_starts_its_own_trace_without_a_carrier(
    spans, client_factory
) -> None:
    """The control for the async hop."""
    # Arrange: a message with no trace context in it at all.
    redis = FakeRedis()
    redis.stream.append(("1-0", {"order_id": "abc", "amount_cents": "100"}))
    recorded: list[str] = []

    async def capture(request, trace_id: str) -> None:
        recorded.append(trace_id)

    # Act
    with detached_context():
        processed = await PaymentsConsumer(redis, capture).poll_once(block_ms=1)

    # Assert: it still runs, on a trace of its own.
    assert processed == 1
    assert recorded[0] != ""


# --------------------------------------------------------------------------
# The wiring itself: build_app must configure telemetry and the instrumentors.
# --------------------------------------------------------------------------


def test_build_app_configures_telemetry_and_the_client_instrumentors(
    monkeypatch,
) -> None:
    """Kills the mutation that removes telemetry configuration altogether.

    Asserted as a call rather than an effect on purpose: the global tracer
    provider is set once per process, so a test that checked the effect would
    pass or fail on test ordering instead of on the code.
    """
    # Arrange
    from demo_app import entrypoint

    configured: list[str] = []
    instrumented: list[bool] = []
    monkeypatch.setattr(
        entrypoint,
        "configure_telemetry",
        lambda settings: configured.append(settings.service_name),
    )
    monkeypatch.setattr(
        entrypoint,
        "install_client_instrumentors",
        lambda: instrumented.append(True),
    )
    monkeypatch.setattr(entrypoint, "install_server_instrumentor", lambda app: None)
    for name, value in {
        "DEMO_SERVICE": "gateway",
        "DEMO_ORDERS_URL": "http://orders:8000",
    }.items():
        monkeypatch.setenv(name, value)

    # Act
    entrypoint.build_app("gateway")

    # Assert
    assert configured == ["gateway"]
    assert instrumented == [True]
