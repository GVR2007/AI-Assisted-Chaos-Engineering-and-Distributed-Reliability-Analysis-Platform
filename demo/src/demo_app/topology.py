"""The demo application's network edges, and the proxy each one runs through.

Every hop between two containers is routed through a named Toxiproxy proxy so
the chaos platform can fault one edge without touching any other. One proxy
per edge is the point: ``orders``'s publish to Redis and ``inventory``'s cache
reads reach the same Redis container, and a fault on one of them must leave
the other alone.

The proxies listen inside the compose network only. Nothing here is published
to the host except Toxiproxy's own control API, which the platform drives.

**Edges are not policies.** :mod:`demo_app.policies` declares the resilience
contract of a *logical* hop; this module declares the *transport* it runs
over, and the two do not line up one to one:

- ``orders -> payments`` is asynchronous over Redis Streams, so its transport
  is ``orders`` to the Redis container, not to the payments service.
- the payments consumer's own read of that stream is a real hop with a real
  proxy, but section 7 gives it no policy, so ``policy_name`` is ``None``
  rather than borrowed from a hop it is not.

``upstream_host`` is what trace attribution is restored to, which is why it
is the transport peer and never the logical one: task 8 discovers edges from
span peer attributes, and a span for the publish names the cache it wrote to.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .config import optional
from .policies import POLICIES_BY_NAME

# The Toxiproxy container's DNS name inside the compose network, and the
# variable that carries it. Unset means the endpoint map is empty and
# nothing rewrites a span, which is the unproxied path the tests compare
# against.
#
# It is NOT an off switch for the running stack, and an earlier comment here
# claimed it was. Compose substitutes ${VAR:-toxiproxy} on an *empty* value
# as well as an unset one, and the per-service addresses below it are
# literals, so emptying this in .env leaves every service dialling the proxy
# with the correction turned off -- which produces exactly the toxiproxy-as-a-
# service topology this module exists to prevent. To run the demo unproxied,
# point the dependency addresses back at the real containers.
TOXIPROXY_HOST_ENV = "DEMO_TOXIPROXY_HOST"
DEFAULT_TOXIPROXY_HOST = "toxiproxy"

# Toxiproxy's own control API. The platform drives it; no service does.
TOXIPROXY_API_PORT = 8474

# Proxy listeners start here. They are container-internal, so they cannot
# collide with the 18080+ host ports, and a gap from those makes a stray
# "connection refused" obvious in a log: a 21xxx port is always a proxy.
FIRST_LISTEN_PORT = 21001

HTTP_SERVICE_PORT = 8000
POSTGRES_PORT = 5432
REDIS_PORT = 6379


class Protocol(StrEnum):
    """What travels over an edge. Toxiproxy is protocol-agnostic; this is
    here so a test can tell an HTTP edge's attribution (a URL) from a
    database edge's (a host and port pair)."""

    HTTP = "http"
    POSTGRES = "postgres"
    REDIS = "redis"


@dataclass(frozen=True, slots=True)
class Edge:
    """One container-to-container hop and the proxy that carries it."""

    name: str
    """The Toxiproxy proxy name. URL-safe, because it is a path segment in
    Toxiproxy's API (``/proxies/{name}``), which ``->`` would not be."""

    caller: str
    upstream_host: str
    """The real container the proxy forwards to, and the peer name a span is
    attributed back to."""

    upstream_port: int
    listen_port: int
    protocol: Protocol
    policy_name: str | None = None
    """The :mod:`demo_app.policies` hop this edge carries, when there is one."""

    def __post_init__(self) -> None:
        if self.policy_name is not None and self.policy_name not in POLICIES_BY_NAME:
            raise ValueError(f"{self.name}: no policy named {self.policy_name!r}")
        if self.listen_port == self.upstream_port:
            raise ValueError(
                f"{self.name}: a proxy that listens on its upstream's port"
                " would forward to itself"
            )

    def listen_address(self) -> str:
        """What Toxiproxy binds. Every interface, inside the proxy container
        only -- the port is never published to the host."""
        return f"0.0.0.0:{self.listen_port}"

    def upstream_address(self) -> str:
        return f"{self.upstream_host}:{self.upstream_port}"


ALL_EDGES: tuple[Edge, ...] = (
    Edge(
        name="gateway-to-orders",
        caller="gateway",
        upstream_host="orders",
        upstream_port=HTTP_SERVICE_PORT,
        listen_port=FIRST_LISTEN_PORT,
        protocol=Protocol.HTTP,
        policy_name="gateway->orders",
    ),
    Edge(
        name="orders-to-inventory",
        caller="orders",
        upstream_host="inventory",
        upstream_port=HTTP_SERVICE_PORT,
        listen_port=FIRST_LISTEN_PORT + 1,
        protocol=Protocol.HTTP,
        policy_name="orders->inventory",
    ),
    Edge(
        name="orders-to-postgres",
        caller="orders",
        upstream_host="demo-postgres",
        upstream_port=POSTGRES_PORT,
        listen_port=FIRST_LISTEN_PORT + 2,
        protocol=Protocol.POSTGRES,
        policy_name="orders->postgres",
    ),
    Edge(
        # The asynchronous hop's transport: orders publishing to the stream.
        name="orders-to-payments",
        caller="orders",
        upstream_host="demo-redis",
        upstream_port=REDIS_PORT,
        listen_port=FIRST_LISTEN_PORT + 3,
        protocol=Protocol.REDIS,
        policy_name="orders->payments",
    ),
    Edge(
        name="inventory-to-redis",
        caller="inventory",
        upstream_host="demo-redis",
        upstream_port=REDIS_PORT,
        listen_port=FIRST_LISTEN_PORT + 4,
        protocol=Protocol.REDIS,
        policy_name="inventory->redis",
    ),
    Edge(
        name="inventory-to-postgres",
        caller="inventory",
        upstream_host="demo-postgres",
        upstream_port=POSTGRES_PORT,
        listen_port=FIRST_LISTEN_PORT + 5,
        protocol=Protocol.POSTGRES,
        policy_name="inventory->postgres",
    ),
    Edge(
        name="payments-to-postgres",
        caller="payments",
        upstream_host="demo-postgres",
        upstream_port=POSTGRES_PORT,
        listen_port=FIRST_LISTEN_PORT + 6,
        protocol=Protocol.POSTGRES,
        policy_name="payments->postgres",
    ),
    Edge(
        # The consumer side of the asynchronous hop. Section 7 gives it no
        # policy, but it is a hop, and a fault on it is how consumer lag is
        # produced rather than simulated.
        name="payments-to-redis",
        caller="payments",
        upstream_host="demo-redis",
        upstream_port=REDIS_PORT,
        listen_port=FIRST_LISTEN_PORT + 7,
        protocol=Protocol.REDIS,
        policy_name=None,
    ),
)

EDGES_BY_NAME: dict[str, Edge] = {edge.name: edge for edge in ALL_EDGES}


def edges_for(caller: str) -> tuple[Edge, ...]:
    return tuple(edge for edge in ALL_EDGES if edge.caller == caller)


def toxiproxy_host(environ: dict[str, str] | None = None) -> str | None:
    """The proxy host, or ``None`` when nothing is proxied."""
    return optional(TOXIPROXY_HOST_ENV, "", environ) or None


def proxy_endpoints(
    environ: dict[str, str] | None = None,
) -> dict[tuple[str, int], Edge]:
    """Map every proxy listener back to the edge it carries.

    Keyed by the address a client actually dials, which is what a span
    records and therefore what attribution has to recognise. Empty when no
    proxy host is configured, so the unproxied path rewrites nothing.
    """
    host = toxiproxy_host(environ)
    if host is None:
        return {}
    return {(host, edge.listen_port): edge for edge in ALL_EDGES}
