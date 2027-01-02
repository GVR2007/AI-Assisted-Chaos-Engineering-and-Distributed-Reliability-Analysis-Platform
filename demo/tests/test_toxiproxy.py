"""Task 6: every edge runs through a proxy of its own, carrying no toxic.

Three things have to agree, and nothing in a running stack would tell you if
they stopped: the edges declared in ``demo_app.topology``, the seed file the
Toxiproxy container is handed, and the addresses the services are configured
to dial. A port that agrees with two of the three is a service that cannot
reach its dependency, or a proxy nobody goes through -- which looks like a
healthy proxy with no traffic, not like a fault.

So all three are asserted against each other here, and the compose file is
parsed rather than run: none of this needs Docker.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from demo_app.policies import ALL_POLICIES
from demo_app.topology import (
    ALL_EDGES,
    TOXIPROXY_API_PORT,
    Edge,
    Protocol,
    edges_for,
    proxy_endpoints,
)

DEMO_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"
PROXY_CONFIG = DEMO_DIR / "toxiproxy" / "proxies.json"
RENDERER = DEMO_DIR / "scripts" / "render_toxiproxy_config.py"

PROXY_SERVICE = "toxiproxy"
APPLICATION_SERVICES = ("gateway", "orders", "inventory", "payments")

# The hop whose transport is not a hop to the service it is named for: it is
# asynchronous over Redis Streams, so orders publishes to the cache.
ASYNCHRONOUS_POLICY = "orders->payments"


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text())


@pytest.fixture(scope="module")
def proxies() -> list[dict[str, Any]]:
    return json.loads(PROXY_CONFIG.read_text())


# --------------------------------------------------------------------------
# The proxy list against the declared edges
# --------------------------------------------------------------------------


def test_every_declared_edge_has_a_proxy(proxies: list[dict[str, Any]]) -> None:
    assert [proxy["name"] for proxy in proxies] == [edge.name for edge in ALL_EDGES]


def test_the_two_edges_the_acceptance_names_are_proxied(
    proxies: list[dict[str, Any]],
) -> None:
    """Named explicitly, so thinning the edge list cannot quietly drop them."""
    # Arrange
    by_name = {proxy["name"]: proxy for proxy in proxies}

    # Assert
    assert by_name["gateway-to-orders"]["upstream"] == "orders:8000"
    assert by_name["orders-to-inventory"]["upstream"] == "inventory:8000"


def test_each_proxy_listens_and_forwards_where_its_edge_says(
    proxies: list[dict[str, Any]],
) -> None:
    by_name = {proxy["name"]: proxy for proxy in proxies}
    for edge in ALL_EDGES:
        proxy = by_name[edge.name]
        assert proxy["listen"] == edge.listen_address()
        assert proxy["upstream"] == edge.upstream_address()
        assert proxy["enabled"] is True


def test_no_proxy_carries_a_toxic_at_rest(proxies: list[dict[str, Any]]) -> None:
    """The acceptance's "behaviour unchanged" clause, asserted at the source.

    A toxic in the seed file would degrade the demo from the moment the stack
    came up, and every measurement taken against it would be of a system
    nobody meant to be running.
    """
    for proxy in proxies:
        assert not proxy.get("toxics"), proxy["name"]
        assert set(proxy) == {"name", "listen", "upstream", "enabled"}, proxy["name"]


def test_the_committed_proxy_file_is_what_the_edges_render_to() -> None:
    """Kills the drift where someone edits one of the two by hand."""
    result = subprocess.run(
        [sys.executable, str(RENDERER), "--check"],
        capture_output=True,
        text=True,
        cwd=DEMO_DIR,
    )
    assert result.returncode == 0, result.stderr


def test_every_edge_has_a_listener_of_its_own() -> None:
    """Two edges on one port would be one proxy, so faulting either is both.

    orders and inventory both reach the same Redis container; the whole point
    of one proxy per edge is that slowing the cache read leaves the payment
    publish alone.
    """
    assert len({edge.listen_port for edge in ALL_EDGES}) == len(ALL_EDGES)
    assert len({edge.name for edge in ALL_EDGES}) == len(ALL_EDGES)


def test_no_proxy_listens_on_the_control_api_port() -> None:
    assert TOXIPROXY_API_PORT not in {edge.listen_port for edge in ALL_EDGES}


# --------------------------------------------------------------------------
# The edges against the policies
# --------------------------------------------------------------------------


def test_every_policy_that_crosses_the_network_is_carried_by_an_edge() -> None:
    carried = {edge.policy_name for edge in ALL_EDGES if edge.policy_name}
    assert carried == {policy.name for policy in ALL_POLICIES}


def test_the_asynchronous_hop_is_proxied_where_it_actually_goes() -> None:
    """Its transport is the cache, not the payments service.

    Pointing this edge at ``payments:8000`` would proxy a connection orders
    never opens, and leave the publish -- the hop section 7 describes --
    unfaultable.
    """
    # Arrange
    edge = next(e for e in ALL_EDGES if e.policy_name == ASYNCHRONOUS_POLICY)

    # Assert
    assert edge.upstream_host == "demo-redis"
    assert edge.protocol is Protocol.REDIS


def test_the_consumer_side_of_the_asynchronous_hop_is_proxied_too() -> None:
    """It has no policy, which is not a reason for it to have no proxy."""
    # Arrange
    edge = next(e for e in ALL_EDGES if e.name == "payments-to-redis")

    # Assert
    assert edge.policy_name is None
    assert edge.caller == "payments"
    assert edge.upstream_host == "demo-redis"


def test_an_edge_cannot_name_a_policy_that_does_not_exist() -> None:
    with pytest.raises(ValueError, match="no policy named"):
        Edge(
            name="gateway-to-nowhere",
            caller="gateway",
            upstream_host="nowhere",
            upstream_port=8000,
            listen_port=21999,
            protocol=Protocol.HTTP,
            policy_name="gateway->nowhere",
        )


def test_a_proxy_cannot_listen_on_the_port_it_forwards_to() -> None:
    """It would accept the connection and then dial itself."""
    with pytest.raises(ValueError, match="forward to itself"):
        Edge(
            name="loop",
            caller="gateway",
            upstream_host="orders",
            upstream_port=8000,
            listen_port=8000,
            protocol=Protocol.HTTP,
        )


# --------------------------------------------------------------------------
# The compose file against the edges
# --------------------------------------------------------------------------


def test_the_proxy_container_is_demo_scoped_and_seeded(
    compose: dict[str, Any],
) -> None:
    service = compose["services"][PROXY_SERVICE]

    assert service["container_name"] == "chaos-demo-toxiproxy"
    assert service["networks"] == ["demo"]
    assert any("/etc/toxiproxy/proxies.json:ro" in v for v in service["volumes"])
    assert any("-config=/etc/toxiproxy/proxies.json" in c for c in service["command"])


def test_only_the_control_api_is_published(compose: dict[str, Any]) -> None:
    """A published listener would let a client skip the service in front of it."""
    # Arrange
    published = compose["services"][PROXY_SERVICE]["ports"]

    # Assert: one mapping, and it ends at the API port inside the container.
    assert len(published) == 1
    assert published[0].endswith(f":{TOXIPROXY_API_PORT}")
    for edge in ALL_EDGES:
        assert not any(str(edge.listen_port) in mapping for mapping in published)


def test_every_application_service_waits_for_the_proxies(
    compose: dict[str, Any],
) -> None:
    """Starting before them is a connection refused on the first request."""
    for name in APPLICATION_SERVICES:
        depends = compose["services"][name]["depends_on"]
        assert depends[PROXY_SERVICE]["condition"] == "service_healthy", name


def test_each_caller_dials_its_own_proxy_port(compose: dict[str, Any]) -> None:
    """The third of the three that have to agree."""
    # Arrange: where each caller's configuration actually points.
    configured = {
        "gateway": {compose["services"]["gateway"]["environment"]["DEMO_ORDERS_URL"]},
        "orders": {
            compose["services"]["orders"]["environment"]["DEMO_INVENTORY_URL"],
            _address(compose, "orders", "DEMO_POSTGRES"),
            _address(compose, "orders", "DEMO_REDIS"),
        },
        "inventory": {
            _address(compose, "inventory", "DEMO_POSTGRES"),
            _address(compose, "inventory", "DEMO_REDIS"),
        },
        "payments": {
            _address(compose, "payments", "DEMO_POSTGRES"),
            _address(compose, "payments", "DEMO_REDIS"),
        },
    }

    # Assert: one configured address per edge, on that edge's listener.
    for caller, addresses in configured.items():
        expected = {
            _expected_address(edge) for edge in edges_for(caller)
        }
        assert addresses == expected, caller


def _address(compose: dict[str, Any], service: str, prefix: str) -> str:
    environment = compose["services"][service]["environment"]
    return f"{environment[f'{prefix}_HOST']}:{environment[f'{prefix}_PORT']}"


def _expected_address(edge: Edge) -> str:
    if edge.protocol is Protocol.HTTP:
        return f"http://{PROXY_SERVICE}:{edge.listen_port}"
    return f"{PROXY_SERVICE}:{edge.listen_port}"


def test_no_service_addresses_a_dependency_directly(compose: dict[str, Any]) -> None:
    """The failure this guards against is a hop that silently cannot be faulted.

    A direct address still works perfectly, which is exactly why nothing at
    runtime would report it: the experiment just has no effect on that hop.
    """
    # Arrange
    upstreams = {edge.upstream_host for edge in ALL_EDGES}

    # Assert
    for name in APPLICATION_SERVICES:
        environment = compose["services"][name]["environment"]
        for key, value in environment.items():
            if not key.endswith(("_HOST", "_URL")):
                continue
            assert not any(
                upstream in str(value) for upstream in upstreams
            ), f"{name}.{key} = {value!r} bypasses its proxy"


def test_the_services_are_told_where_their_proxies_are(
    compose: dict[str, Any],
) -> None:
    """Without it a service dials the proxy and attributes the span to it."""
    for name in APPLICATION_SERVICES:
        environment = compose["services"][name]["environment"]
        assert "DEMO_TOXIPROXY_HOST" in environment, name


def test_the_endpoint_map_covers_every_edge_when_a_proxy_host_is_set() -> None:
    endpoints = proxy_endpoints({"DEMO_TOXIPROXY_HOST": PROXY_SERVICE})

    assert set(endpoints.values()) == set(ALL_EDGES)
    assert all(host == PROXY_SERVICE for host, _port in endpoints)


def test_nothing_is_proxied_when_no_proxy_host_is_configured() -> None:
    """The unproxied path the attribution test compares against."""
    assert proxy_endpoints({}) == {}
    assert proxy_endpoints({"DEMO_TOXIPROXY_HOST": ""}) == {}
