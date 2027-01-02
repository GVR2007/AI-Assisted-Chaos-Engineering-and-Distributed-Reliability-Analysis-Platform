"""Keep a span's peer the service it meant to reach, not the proxy in between.

Every hop runs through Toxiproxy (see :mod:`demo_app.topology`), so the
address a client dials is a proxy listener. Left alone, the instrumentations
would record that listener as the peer, and task 8 -- which derives the
service graph from span peer attributes -- would discover ``toxiproxy`` as a
service sitting between every pair of real ones. Section 13 of the design
calls this out as the reason task 6 owns the problem.

So the transport endpoint is replaced by the one it stands for, and the proxy
is recorded alongside rather than hidden:

- ``chaos.proxy.name`` names the Toxiproxy proxy the hop went through;
- ``chaos.proxy.endpoint`` keeps the address that was really dialled.

Nothing is lost -- a reader can still see the hop was proxied -- and the
attributes the topology is built from say what they said before any proxy
existed.

**Why two installation points, which looks redundant and is not.** The
instrumentations do not agree on when peer attributes are set:

- ``httpx`` and ``asyncpg`` pass them to ``start_as_current_span``, so they
  exist by the time a :class:`~opentelemetry.sdk.trace.SpanProcessor` sees
  ``on_start`` and a correction there survives;
- ``redis`` starts the span first and calls ``_set_connection_attributes``
  *inside* it, which happens after ``on_start`` has already run and would
  overwrite the correction. Its ``request_hook`` runs after that call, so
  that is where the Redis edges are fixed.

A single mechanism would therefore be silently wrong for one of the three.
``restore_peer`` is idempotent, so applying both to the same span is safe.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.sdk.trace import Span, SpanProcessor

from .topology import Edge

# Old semantic conventions, which is what this dependency set emits today,
# and the stable ones it would emit under OTEL_SEMCONV_STABILITY_OPT_IN.
# Both are handled so opting in later cannot quietly stop the correction.
PEER_NAME_ATTRIBUTES = ("net.peer.name", "server.address")
PEER_PORT_ATTRIBUTES = ("net.peer.port", "server.port")
URL_ATTRIBUTES = ("http.url", "url.full")

PROXY_NAME_ATTRIBUTE = "chaos.proxy.name"
PROXY_ENDPOINT_ATTRIBUTE = "chaos.proxy.endpoint"

Endpoints = Mapping[tuple[str, int], Edge]


def _as_port(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _matched_by_host_and_port(span: Span, endpoints: Endpoints) -> Edge | None:
    """The edge a span's peer attributes name, if they name a proxy."""
    attributes = span.attributes or {}
    for name_attribute in PEER_NAME_ATTRIBUTES:
        host = attributes.get(name_attribute)
        if not isinstance(host, str):
            continue
        for port_attribute in PEER_PORT_ATTRIBUTES:
            port = _as_port(attributes.get(port_attribute))
            if port is not None and (host, port) in endpoints:
                return endpoints[(host, port)]
    return None


def _matched_by_url(span: Span, endpoints: Endpoints) -> tuple[Edge, str, str] | None:
    """The edge a span's URL names, with the attribute and the rewritten URL."""
    attributes = span.attributes or {}
    for url_attribute in URL_ATTRIBUTES:
        url = attributes.get(url_attribute)
        if not isinstance(url, str) or not url:
            continue
        parts = urlsplit(url)
        port = _as_port(parts.port)
        if parts.hostname is None or port is None:
            continue
        edge = endpoints.get((parts.hostname, port))
        if edge is None:
            continue
        rewritten = urlunsplit(
            parts._replace(netloc=f"{edge.upstream_host}:{edge.upstream_port}")
        )
        return edge, url_attribute, rewritten
    return None


def restore_peer(span: Span, endpoints: Endpoints) -> Edge | None:
    """Point ``span``'s peer attributes at the service behind the proxy.

    Returns the edge that was corrected, or ``None`` when the span did not go
    through a proxy -- which is every span when no proxy is configured, and
    every server-side span in any case. Safe to call twice: once corrected,
    the attributes no longer name a proxy listener, so the second call
    matches nothing.
    """
    if not endpoints or not span.is_recording():
        return None

    url_match = _matched_by_url(span, endpoints)
    if url_match is not None:
        edge, url_attribute, rewritten = url_match
        span.set_attribute(url_attribute, rewritten)
    else:
        edge = _matched_by_host_and_port(span, endpoints)
        if edge is None:
            return None

    attributes = span.attributes or {}
    for name_attribute in PEER_NAME_ATTRIBUTES:
        if name_attribute in attributes:
            span.set_attribute(name_attribute, edge.upstream_host)
    for port_attribute in PEER_PORT_ATTRIBUTES:
        if port_attribute in attributes:
            span.set_attribute(port_attribute, edge.upstream_port)

    span.set_attribute(PROXY_NAME_ATTRIBUTE, edge.name)
    span.set_attribute(
        PROXY_ENDPOINT_ATTRIBUTE,
        f"{_proxy_host(endpoints, edge)}:{edge.listen_port}",
    )
    return edge


def _proxy_host(endpoints: Endpoints, edge: Edge) -> str:
    for (host, port), candidate in endpoints.items():
        if candidate is edge and port == edge.listen_port:
            return host
    return ""  # pragma: no cover - an edge always comes out of the map


class PeerAttributionProcessor(SpanProcessor):
    """Corrects the spans whose peer attributes exist at span start.

    That is the ``httpx`` and ``asyncpg`` edges. Redis is corrected by
    :func:`redis_request_hook` instead, for the ordering reason in this
    module's docstring.
    """

    def __init__(self, endpoints: Endpoints) -> None:
        self._endpoints = endpoints

    def on_start(self, span: Span, parent_context: Any | None = None) -> None:
        restore_peer(span, self._endpoints)


def make_redis_request_hook(endpoints: Endpoints) -> Any:
    """A ``RedisInstrumentor`` hook that corrects the peer after Redis sets it."""

    def hook(span: Span, instance: Any, args: Any, kwargs: Any) -> None:
        restore_peer(span, endpoints)

    return hook
