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
from opentelemetry.trace import SpanKind

from .topology import Edge

# Old semantic conventions, which is what this dependency set emits today,
# and the stable ones it would emit under OTEL_SEMCONV_STABILITY_OPT_IN.
# Both are handled so opting in later cannot quietly stop the correction.
PEER_NAME_ATTRIBUTES = ("net.peer.name", "server.address", "network.peer.address")
PEER_PORT_ATTRIBUTES = ("net.peer.port", "server.port", "network.peer.port")
URL_ATTRIBUTES = ("http.url", "url.full")
# The ASGI instrumentation writes the Host header here as ``host:port``.
# A server span behind a proxy therefore names the proxy, and task 8 would
# read a service that does not exist.
AUTHORITY_ATTRIBUTES = ("http.server_name",)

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
    """Corrects the client spans whose peer attributes exist at span start.

    That is the ``httpx`` and ``asyncpg`` edges. Redis is corrected by
    :func:`make_redis_request_hook` and the server side by
    :func:`make_server_request_hook`, for the ordering reason in this
    module's docstring.

    **Client spans only, and that is load-bearing.** Applied to a server
    span this did active harm: the ASGI instrumentation builds ``http.url``
    from the Host header, so a request that arrived through a proxy matched
    here, and ``net.peer.port`` -- which on a server span is the remote
    client's ephemeral port, not a peer's -- was overwritten with the
    upstream's. The instrumentation then rewrote its own attributes
    afterwards, so the only lasting trace was a spurious ``chaos.proxy.*``
    on a span that had not been corrected at all.
    """

    def __init__(self, endpoints: Endpoints) -> None:
        self._endpoints = endpoints

    def on_start(self, span: Span, parent_context: Any | None = None) -> None:
        if span.kind is not SpanKind.CLIENT:
            return
        restore_peer(span, self._endpoints)


def restore_server_authority(span: Span, endpoints: Endpoints) -> Edge | None:
    """Name the service in a server span, and touch nothing else.

    Deliberately narrower than :func:`restore_peer`, because on a server
    span the peer attributes mean the opposite thing. ``net.peer.port``
    there is the *remote client's* ephemeral port; rewriting it to the
    upstream's port does not correct anything, it destroys the one number
    that says who called. An earlier version of this hook reused
    ``restore_peer`` and did exactly that -- a span recording the caller's
    port 58215 when the caller was on 35500.

    So this rewrites only what genuinely names the callee: the URL the
    request was made to, and the Host authority it carried.
    """
    if not endpoints or not span.is_recording():
        return None

    attributes = span.attributes or {}
    edge: Edge | None = None

    url_match = _matched_by_url(span, endpoints)
    if url_match is not None:
        edge, url_attribute, rewritten = url_match
        span.set_attribute(url_attribute, rewritten)

    for authority_attribute in AUTHORITY_ATTRIBUTES:
        authority = attributes.get(authority_attribute)
        if not isinstance(authority, str) or ":" not in authority:
            continue
        host, _, port = authority.rpartition(":")
        matched = endpoints.get((host, _as_port(port) or -1))
        if matched is None:
            continue
        edge = edge or matched
        span.set_attribute(
            authority_attribute, f"{matched.upstream_host}:{matched.upstream_port}"
        )

    if edge is None:
        return None
    span.set_attribute(PROXY_NAME_ATTRIBUTE, edge.name)
    span.set_attribute(
        PROXY_ENDPOINT_ATTRIBUTE,
        f"{_proxy_host(endpoints, edge)}:{edge.listen_port}",
    )
    return edge


def make_server_request_hook(endpoints: Endpoints) -> Any:
    """A FastAPI ``server_request_hook`` that names the service, not the proxy.

    A client behind a proxy sends ``Host: toxiproxy:21002``, so the server
    span the callee records says it was asked for a URL on the proxy. Task 8
    reading that would discover a service that does not exist -- the same
    corruption this module exists to prevent, on the other side of the wire.

    It has to be a hook rather than the span processor because the ASGI
    instrumentation calls ``set_attributes`` and only then the hook
    (``asgi/__init__.py``: the attributes go in at one line, the hook is
    invoked at the next), so a correction made at ``on_start`` is
    overwritten before anyone sees it.
    """

    def hook(span: Span, scope: Any) -> None:
        restore_server_authority(span, endpoints)

    return hook


def make_redis_request_hook(endpoints: Endpoints) -> Any:
    """A ``RedisInstrumentor`` hook that corrects the peer after Redis sets it."""

    def hook(span: Span, instance: Any, args: Any, kwargs: Any) -> None:
        restore_peer(span, endpoints)

    return hook
