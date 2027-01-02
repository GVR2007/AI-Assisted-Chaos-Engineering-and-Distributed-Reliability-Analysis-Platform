"""Task 6's third clause: a proxy in the path must not move the edge.

Task 8 derives the service graph from span peer attributes. Every hop now
runs through Toxiproxy, so without this the graph would show ``toxiproxy``
between every pair of real services -- and it would look plausible, which is
why the design (section 13) made it task 6's problem rather than task 8's.

The central test runs the *same* request twice over real loopback sockets,
once straight at the upstream and once through a transparent forwarder
standing in for a proxy carrying no toxic, and compares the spans. Anything
the proxy leaks into attribution shows up as a difference.

A span-count or single-run assertion would not do it: a run that is only
ever proxied has nothing to be identical *to*, and the attribute could be
wrong in both runs and still match itself.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from demo_app.clients.http import ResilientHttpClient
from demo_app.peer_attribution import (
    URL_ATTRIBUTES,
    PROXY_ENDPOINT_ATTRIBUTE,
    PROXY_NAME_ATTRIBUTE,
    PeerAttributionProcessor,
    make_redis_request_hook,
    restore_peer,
    restore_server_authority,
)
from demo_app.policies import ORDERS_TO_INVENTORY
from demo_app.topology import Edge, Protocol
from telemetry_support import force_tracer_provider, tcp_forwarder

STOCK_BODY = b'{"sku": "demo-widget", "quantity": 10, "source": "redis"}'
PROXY_ATTRIBUTES = (PROXY_NAME_ATTRIBUTE, PROXY_ENDPOINT_ATTRIBUTE)

# The attributes a peer can be read out of, which is what task 8 builds the
# service graph from and therefore all this has to hold for. Both the current
# and the stable semantic conventions, so an opt-in cannot narrow the test
# without anyone noticing.
PEER_ATTRIBUTES = (
    "net.peer.name",
    "server.address",
    "http.url",
    "url.full",
)


class _Upstream(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's API
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(STOCK_BODY)))
        self.end_headers()
        self.wfile.write(STOCK_BODY)

    def log_message(self, *_args: object) -> None:
        """Keep the test output clean."""


@pytest.fixture
def upstream() -> Iterator[tuple[str, int]]:
    """A real HTTP server, so the instrumented transport is in the path."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[0], server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def _edge_through(proxy_port: int, upstream: tuple[str, int]) -> Edge:
    return Edge(
        name="orders-to-inventory",
        caller="orders",
        upstream_host=upstream[0],
        upstream_port=upstream[1],
        listen_port=proxy_port,
        protocol=Protocol.HTTP,
        policy_name="orders->inventory",
    )


async def _call_and_collect(
    base_url: str, endpoints: dict[tuple[str, int], Edge]
) -> tuple[Any, list[dict[str, Any]]]:
    """One real request, returning its body and the client spans it produced.

    The processor is installed in both runs, exactly as production installs
    it unconditionally: with an empty endpoint map it must do nothing at all.
    """
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(PeerAttributionProcessor(endpoints))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    force_tracer_provider(provider)

    instrumentor = HTTPXClientInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    instrumentor.instrument()
    client = ResilientHttpClient(ORDERS_TO_INVENTORY, base_url=base_url)
    try:
        body = await client.get_json("/stock/demo-widget")
    finally:
        await client.aclose()
        instrumentor.uninstrument()

    spans = [
        {key: value for key, value in (span.attributes or {}).items()}
        for span in exporter.get_finished_spans()
    ]
    return body, spans


def _peer_bearing(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The spans a peer can be read out of, without the proxy annotations.

    The demo's own ``demo.hop`` span names no peer, so it is not part of the
    comparison -- and it could not be: ``demo_app.execute`` takes its tracer
    at import, so under a provider this suite has forced twice it reports to
    whichever came first. That is an artefact of forcing the provider, not
    something a service does, and including the span would test the artefact.
    """
    return [
        {
            key: value
            for key, value in attributes.items()
            if key not in PROXY_ATTRIBUTES
        }
        for attributes in spans
        if any(key in attributes for key in PEER_ATTRIBUTES)
    ]


# --------------------------------------------------------------------------
# The acceptance criterion
# --------------------------------------------------------------------------


async def test_trace_attribution_is_identical_with_and_without_a_proxy(
    upstream: tuple[str, int],
) -> None:
    """The same hop, twice, over real sockets. Only the address differs."""
    # Arrange / Act: straight at the upstream, nothing proxied.
    direct_body, direct_spans = await _call_and_collect(
        f"http://{upstream[0]}:{upstream[1]}", {}
    )

    # Act: the same hop through a transparent proxy.
    with tcp_forwarder(upstream) as proxy:
        edge = _edge_through(proxy[1], upstream)
        proxied_body, proxied_spans = await _call_and_collect(
            f"http://{proxy[0]}:{proxy[1]}", {(proxy[0], proxy[1]): edge}
        )

    # Assert: the response is the same, and so is every attribute the
    # topology is built from.
    assert proxied_body == direct_body
    direct_peers = _peer_bearing(direct_spans)
    assert direct_peers, "the direct run produced no peer span to compare against"
    assert _peer_bearing(proxied_spans) == direct_peers


async def test_the_proxied_run_really_did_go_through_the_proxy(
    upstream: tuple[str, int],
) -> None:
    """The control. Without it the test above passes if nothing is proxied.

    A map that matched nothing would leave the spans identical for the
    uninteresting reason, so the proxy is asserted to have been recorded and
    to have been a different address from the upstream.
    """
    # Arrange / Act
    with tcp_forwarder(upstream) as proxy:
        edge = _edge_through(proxy[1], upstream)
        _body, spans = await _call_and_collect(
            f"http://{proxy[0]}:{proxy[1]}", {(proxy[0], proxy[1]): edge}
        )

    # Assert
    assert proxy[1] != upstream[1]
    recorded = [span for span in spans if PROXY_NAME_ATTRIBUTE in span]
    assert recorded, spans
    assert recorded[0][PROXY_NAME_ATTRIBUTE] == "orders-to-inventory"
    assert recorded[0][PROXY_ENDPOINT_ATTRIBUTE] == f"{proxy[0]}:{proxy[1]}"


async def test_the_peer_in_the_span_is_the_service_not_the_proxy(
    upstream: tuple[str, int],
) -> None:
    """Stated directly, because the comparison above could drift with both runs."""
    # Arrange / Act
    with tcp_forwarder(upstream) as proxy:
        edge = _edge_through(proxy[1], upstream)
        _body, spans = await _call_and_collect(
            f"http://{proxy[0]}:{proxy[1]}", {(proxy[0], proxy[1]): edge}
        )

    # Assert: the URL names the upstream's port, never the listener's.
    # Read under whichever convention is in force: the attribute is
    # http.url by default and url.full under OTEL_SEMCONV_STABILITY_OPT_IN,
    # and a test that knew only the first reported a pass under the second
    # while the correction was in fact broken.
    urls = [
        span[name]
        for span in spans
        for name in URL_ATTRIBUTES
        if name in span
    ]
    assert urls, spans
    for url in urls:
        assert f":{upstream[1]}/" in url, url
        assert str(proxy[1]) not in url, url


# --------------------------------------------------------------------------
# The rewriting itself, against each instrumentation's attribute names
# --------------------------------------------------------------------------


@pytest.fixture
def recording_span() -> Iterator[Any]:
    provider = TracerProvider()
    force_tracer_provider(provider)
    tracer = trace_api.get_tracer("test")
    with tracer.start_as_current_span("peer") as span:
        yield span


ENDPOINT = ("toxiproxy", 21003)
POSTGRES_EDGE = Edge(
    name="orders-to-postgres",
    caller="orders",
    upstream_host="demo-postgres",
    upstream_port=5432,
    listen_port=21003,
    protocol=Protocol.POSTGRES,
    policy_name="orders->postgres",
)
ENDPOINTS = {ENDPOINT: POSTGRES_EDGE}


@pytest.mark.parametrize(
    ("name_attribute", "port_attribute"),
    [
        # What asyncpg and redis emit today.
        ("net.peer.name", "net.peer.port"),
        # What they emit under OTEL_SEMCONV_STABILITY_OPT_IN, so opting in
        # later cannot quietly stop the correction.
        ("server.address", "server.port"),
        # What httpx adds under the same opt-in. These were missing, and
        # the span came out carrying the proxy address while every test
        # passed -- the gap that made this parametrisation look thorough
        # when it was only a list of the names the code already knew.
        ("network.peer.address", "network.peer.port"),
    ],
)
def test_a_database_peer_is_restored_under_either_semantic_convention(
    recording_span: Any, name_attribute: str, port_attribute: str
) -> None:
    # Arrange
    recording_span.set_attribute(name_attribute, "toxiproxy")
    recording_span.set_attribute(port_attribute, 21003)

    # Act
    edge = restore_peer(recording_span, ENDPOINTS)

    # Assert
    assert edge is POSTGRES_EDGE
    assert recording_span.attributes[name_attribute] == "demo-postgres"
    assert recording_span.attributes[port_attribute] == 5432
    assert recording_span.attributes[PROXY_NAME_ATTRIBUTE] == "orders-to-postgres"


def test_a_span_that_did_not_go_through_a_proxy_is_left_alone(
    recording_span: Any,
) -> None:
    # Arrange: the right host, a port no proxy listens on.
    recording_span.set_attribute("net.peer.name", "toxiproxy")
    recording_span.set_attribute("net.peer.port", 9999)

    # Act
    edge = restore_peer(recording_span, ENDPOINTS)

    # Assert
    assert edge is None
    assert recording_span.attributes["net.peer.name"] == "toxiproxy"
    assert PROXY_NAME_ATTRIBUTE not in recording_span.attributes


def test_restoring_twice_changes_nothing_the_first_call_did_not(
    recording_span: Any,
) -> None:
    """Both installation points can see one span; the second must be inert."""
    # Arrange
    recording_span.set_attribute("net.peer.name", "toxiproxy")
    recording_span.set_attribute("net.peer.port", 21003)

    # Act
    restore_peer(recording_span, ENDPOINTS)
    after_first = dict(recording_span.attributes)
    assert restore_peer(recording_span, ENDPOINTS) is None

    # Assert
    assert dict(recording_span.attributes) == after_first


def test_nothing_is_rewritten_when_no_proxy_is_configured(
    recording_span: Any,
) -> None:
    # Arrange
    recording_span.set_attribute("net.peer.name", "toxiproxy")
    recording_span.set_attribute("net.peer.port", 21003)

    # Act
    edge = restore_peer(recording_span, {})

    # Assert
    assert edge is None
    assert recording_span.attributes["net.peer.name"] == "toxiproxy"


# --------------------------------------------------------------------------
# Redis sets its peer after the span starts, so it needs the hook
# --------------------------------------------------------------------------


def test_the_redis_hook_corrects_a_peer_set_after_the_span_started(
    recording_span: Any,
) -> None:
    """Reproduces the ordering that makes a span processor insufficient.

    ``RedisInstrumentor`` starts the span and only then calls
    ``_set_connection_attributes``, so ``on_start`` has already run and its
    correction is overwritten. The hook runs after that call instead.
    """
    # Arrange: on_start fires before Redis knows its connection.
    PeerAttributionProcessor(ENDPOINTS).on_start(recording_span)
    assert PROXY_NAME_ATTRIBUTE not in recording_span.attributes

    # Act: Redis sets the peer, then the hook runs.
    recording_span.set_attribute("net.peer.name", "toxiproxy")
    recording_span.set_attribute("net.peer.port", 21003)
    make_redis_request_hook(ENDPOINTS)(recording_span, None, (), {})

    # Assert
    assert recording_span.attributes["net.peer.name"] == "demo-postgres"
    assert recording_span.attributes[PROXY_NAME_ATTRIBUTE] == "orders-to-postgres"


def test_the_instrumentors_are_installed_with_the_redis_hook(monkeypatch) -> None:
    """Kills the mutation that installs Redis without a hook.

    Asserted at the call, because a Redis span needs a server to exist and
    this suite deliberately has none.
    """
    # Arrange
    from demo_app import entrypoint

    captured: dict[str, Any] = {}

    class FakeRedisInstrumentor:
        def instrument(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setenv("DEMO_TOXIPROXY_HOST", "toxiproxy")
    monkeypatch.setitem(
        __import__("sys").modules,
        "opentelemetry.instrumentation.redis",
        type(
            "module",
            (),
            {"RedisInstrumentor": FakeRedisInstrumentor},
        ),
    )

    # Act
    entrypoint.install_client_instrumentors()

    # Assert
    assert callable(captured.get("request_hook"))


# --------------------------------------------------------------------------
# URLs that name no proxy
# --------------------------------------------------------------------------

HTTP_ENDPOINT = ("toxiproxy", 21001)
HTTP_EDGE = Edge(
    name="gateway-to-orders",
    caller="gateway",
    upstream_host="orders",
    upstream_port=8000,
    listen_port=21001,
    protocol=Protocol.HTTP,
    policy_name="gateway->orders",
)
HTTP_ENDPOINTS = {HTTP_ENDPOINT: HTTP_EDGE}


def test_a_url_with_no_port_names_no_proxy(recording_span: Any) -> None:
    """Every proxy listener has a port, so a portless URL is a direct call.

    Guessing the scheme's default port here would rewrite a hop that never
    went through a proxy, which is the same corruption in the other
    direction.
    """
    # Arrange
    recording_span.set_attribute("http.url", "http://toxiproxy/stock/demo-widget")

    # Act
    edge = restore_peer(recording_span, HTTP_ENDPOINTS)

    # Assert
    assert edge is None
    assert recording_span.attributes["http.url"] == "http://toxiproxy/stock/demo-widget"


def test_a_url_to_something_that_is_not_a_proxy_is_left_alone(
    recording_span: Any,
) -> None:
    # Arrange
    recording_span.set_attribute("http.url", "http://orders:8000/orders")

    # Act
    edge = restore_peer(recording_span, HTTP_ENDPOINTS)

    # Assert
    assert edge is None
    assert recording_span.attributes["http.url"] == "http://orders:8000/orders"


def test_the_url_keeps_its_path_and_query_when_the_peer_is_restored(
    recording_span: Any,
) -> None:
    """Only the authority moves; a rewritten path would change the operation."""
    # Arrange
    recording_span.set_attribute(
        "http.url", "http://toxiproxy:21001/orders?replay=1"
    )

    # Act
    edge = restore_peer(recording_span, HTTP_ENDPOINTS)

    # Assert
    assert edge is HTTP_EDGE
    assert (
        recording_span.attributes["http.url"] == "http://orders:8000/orders?replay=1"
    )


# --------------------------------------------------------------------------
# Server spans. The clause says attribution is identical, not "on the client
# side". A request that arrived through a proxy must not leave a span naming
# the proxy either.
# --------------------------------------------------------------------------


def _server_span(url: str, authority: str, peer_port: int) -> Any:
    """A span shaped like the one the ASGI instrumentation produces."""
    provider = TracerProvider()
    force_tracer_provider(provider)
    tracer = trace_api.get_tracer("test")
    span = tracer.start_span("GET /stock/{sku}", kind=trace_api.SpanKind.SERVER)
    span.set_attribute("http.url", url)
    span.set_attribute("http.server_name", authority)
    span.set_attribute("net.peer.port", peer_port)
    return span


def test_a_server_span_is_named_for_the_service_not_the_proxy() -> None:
    """The ASGI instrumentation builds these from the Host header.

    Behind a proxy that header names the proxy, so task 8 reading the server
    span would discover a service that does not exist.
    """
    # Arrange
    span = _server_span("http://toxiproxy:21001/orders", "toxiproxy:21001", 35500)

    # Act
    edge = restore_server_authority(span, HTTP_ENDPOINTS)

    # Assert
    assert edge is HTTP_EDGE
    assert span.attributes["http.url"] == "http://orders:8000/orders"
    assert span.attributes["http.server_name"] == "orders:8000"


def test_a_server_span_keeps_the_port_of_the_client_that_called_it() -> None:
    """The regression this split exists to prevent.

    On a server span `net.peer.port` is the *caller's* ephemeral port, not a
    peer's. An earlier version of the hook reused `restore_peer` and
    overwrote it with the upstream's port, destroying the one number that
    says who called.
    """
    # Arrange
    span = _server_span("http://toxiproxy:21001/orders", "toxiproxy:21001", 35500)

    # Act
    restore_server_authority(span, HTTP_ENDPOINTS)

    # Assert
    assert span.attributes["net.peer.port"] == 35500


def test_the_processor_leaves_server_spans_alone() -> None:
    """It runs at on_start, where the instrumentation overwrites it anyway.

    Applied to a server span it only ever left a spurious `chaos.proxy.*`
    on a span it had not corrected.
    """
    # Arrange
    span = _server_span("http://toxiproxy:21001/orders", "toxiproxy:21001", 35500)

    # Act
    PeerAttributionProcessor(HTTP_ENDPOINTS).on_start(span)

    # Assert
    assert PROXY_NAME_ATTRIBUTE not in span.attributes
    assert span.attributes["http.url"] == "http://toxiproxy:21001/orders"


def test_a_server_span_that_did_not_come_through_a_proxy_is_untouched() -> None:
    # Arrange
    span = _server_span("http://orders:8000/orders", "orders:8000", 35500)

    # Act / Assert
    assert restore_server_authority(span, HTTP_ENDPOINTS) is None
    assert PROXY_NAME_ATTRIBUTE not in span.attributes


# --------------------------------------------------------------------------
# The production wiring. Every correction above is inert unless these three
# installation points exist, and each of them was deletable without a single
# test noticing.
# --------------------------------------------------------------------------


def test_configure_telemetry_installs_the_peer_processor(monkeypatch) -> None:
    """Deleting this line left all 329 tests passing.

    Every httpx and asyncpg span would then name the proxy, which is the
    whole failure task 6 exists to prevent.
    """
    # Arrange
    from demo_app import telemetry
    from demo_app.config import TelemetrySettings

    monkeypatch.setenv("DEMO_TOXIPROXY_HOST", "toxiproxy")
    telemetry.reset_for_tests()
    installed: list[Any] = []
    real_add = TracerProvider.add_span_processor

    def record(self, processor):  # noqa: ANN001 - patched method
        installed.append(processor)
        return real_add(self, processor)

    monkeypatch.setattr(TracerProvider, "add_span_processor", record)

    # Act
    telemetry.configure_telemetry(
        TelemetrySettings(
            service_name="orders", otlp_endpoint=None, export_interval_millis=5000
        )
    )

    # Assert
    processors = [p for p in installed if isinstance(p, PeerAttributionProcessor)]
    assert processors, "no PeerAttributionProcessor was installed"
    assert processors[0]._endpoints, "the processor was installed with no endpoints"
    telemetry.reset_for_tests()


def test_the_server_instrumentor_is_given_a_hook_that_corrects(monkeypatch) -> None:
    """Asserting the hook is merely `callable` passed with an empty map."""
    # Arrange
    from demo_app import entrypoint

    monkeypatch.setenv("DEMO_TOXIPROXY_HOST", "toxiproxy")
    captured: dict[str, Any] = {}

    class FakeFastAPIInstrumentor:
        @staticmethod
        def instrument_app(app, **kwargs):
            captured.update(kwargs)

    module = type("m", (), {"FastAPIInstrumentor": FakeFastAPIInstrumentor})
    monkeypatch.setitem(
        __import__("sys").modules, "opentelemetry.instrumentation.fastapi", module
    )

    # Act
    entrypoint.install_server_instrumentor(object())

    # Assert: the hook must actually correct a span, not merely exist.
    hook = captured.get("server_request_hook")
    assert callable(hook)
    span = _server_span("http://toxiproxy:21001/orders", "toxiproxy:21001", 35500)
    hook(span, {})
    assert span.attributes["http.url"] == "http://orders:8000/orders"


def test_the_redis_hook_is_given_endpoints_that_work(monkeypatch) -> None:
    """`make_redis_request_hook({})` satisfied the old assertion."""
    # Arrange
    from demo_app import entrypoint

    monkeypatch.setenv("DEMO_TOXIPROXY_HOST", "toxiproxy")
    captured: dict[str, Any] = {}

    class FakeRedisInstrumentor:
        def instrument(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    module = type("m", (), {"RedisInstrumentor": FakeRedisInstrumentor})
    monkeypatch.setitem(
        __import__("sys").modules, "opentelemetry.instrumentation.redis", module
    )

    # Act
    entrypoint.install_client_instrumentors()

    # Assert: the hook corrects a real Redis-shaped span.
    hook = captured["request_hook"]
    provider = TracerProvider()
    force_tracer_provider(provider)
    with trace_api.get_tracer("test").start_as_current_span("redis") as span:
        span.set_attribute("net.peer.name", "toxiproxy")
        span.set_attribute("net.peer.port", 21004)
        hook(span, None, (), {})
        assert span.attributes["net.peer.name"] == "demo-redis"
