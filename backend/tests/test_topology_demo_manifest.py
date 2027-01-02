"""Task 7's acceptance clause, against the demo's real manifest.

> Ingesting the demo app's manifests produces the expected set of service,
> database and cache nodes with their declared edges.

"Expected" is derived here from two oracles that are not the implementation:

1. ``demo/docker-compose.yml`` itself, parsed at test time. The derivations
   below are deliberately naive -- plain dictionary access and one URL regex,
   with no interpolation, validation or merging -- so they are a second
   reading of the manifest rather than a copy of the ingester. Rename a demo
   service and these assertions fail.
2. Design section 7, which names the demo's hops in prose. Those expectations
   are written out literally, because a document is not machine-readable and
   agreeing with the manifest is exactly what is being checked.

A fixture file would satisfy neither: it would agree with whatever the
ingester produced on the day it was written.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml
from project_paths import DEMO_COMPOSE_FILE

from chaos_platform.topology import EdgeProtocol, EdgeSource, NodeKind, TopologyGraph
from chaos_platform.topology.compose import ingest_compose_file

#: `scheme://host[:port]`, with nothing else assumed about the value.
URL = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<host>[^:/\s]+)(?::(?P<port>\d+))?")

HOST_SUFFIX = "_HOST"
PORT_SUFFIX = "_PORT"


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    return yaml.safe_load(DEMO_COMPOSE_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def services(manifest: dict[str, Any]) -> dict[str, Any]:
    return manifest["services"]


@pytest.fixture(scope="module")
def graph() -> TopologyGraph:
    return ingest_compose_file(DEMO_COMPOSE_FILE)


def environment_of(service: dict[str, Any]) -> dict[str, str]:
    """The service's environment mapping, as written in the manifest."""
    return {str(k): str(v) for k, v in service.get("environment", {}).items()}


def depends_on_pairs(services: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (name, str(upstream))
        for name, service in services.items()
        for upstream in service.get("depends_on", {})
    }


def url_declarations(services: dict[str, Any]) -> dict[tuple[str, str], tuple[str, int]]:
    """Every ``scheme://service:port`` environment value, by caller and upstream."""
    found: dict[tuple[str, str], tuple[str, int]] = {}
    for name, service in services.items():
        for value in environment_of(service).values():
            match = URL.fullmatch(value.rstrip("/"))
            if match is None or match["host"] not in services:
                continue
            found[(name, match["host"])] = (match["scheme"], int(match["port"]))
    return found


def host_declarations(services: dict[str, Any]) -> dict[tuple[str, str], int]:
    """Every ``*_HOST`` environment value naming a service, with its ``*_PORT``."""
    found: dict[tuple[str, str], int] = {}
    for name, service in services.items():
        environment = environment_of(service)
        for key, value in environment.items():
            if not key.endswith(HOST_SUFFIX) or value not in services:
                continue
            port = environment[key[: -len(HOST_SUFFIX)] + PORT_SUFFIX]
            found[(name, value)] = int(port)
    return found


def test_the_node_set_is_exactly_the_manifests_services(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    assert services, "the demo manifest declares no services"
    assert {node.name for node in graph.nodes} == set(services)


def test_every_node_carries_the_image_or_build_the_manifest_gave_it(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    for name, service in services.items():
        node = graph.node(name)
        assert node.image == service.get("image")
        assert node.container_name == service.get("container_name")


def test_the_postgres_container_is_the_database_node(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    # Arrange: found by image, so renaming the service cannot hide it.
    expected = {
        name
        for name, service in services.items()
        if "postgres" in str(service.get("image", ""))
    }

    # Assert
    assert expected, "the demo manifest no longer runs a Postgres image"
    assert {n.name for n in graph.nodes_of_kind(NodeKind.DATABASE)} == expected


def test_the_redis_container_is_the_cache_node(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    expected = {
        name
        for name, service in services.items()
        if "redis" in str(service.get("image", ""))
    }

    assert expected, "the demo manifest no longer runs a Redis image"
    assert {n.name for n in graph.nodes_of_kind(NodeKind.CACHE)} == expected


def test_every_built_container_is_a_service_node(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    expected = {name for name, service in services.items() if "build" in service}

    assert expected, "the demo manifest builds nothing"
    assert {n.name for n in graph.nodes_of_kind(NodeKind.SERVICE)} == expected


def test_all_three_kinds_the_acceptance_names_are_populated(
    graph: TopologyGraph,
) -> None:
    # Service, database and cache. A classifier that collapsed two of them
    # into one would still satisfy the per-kind tests above if the other set
    # happened to be empty, so each is required to be non-empty here.
    populated = {kind for kind in NodeKind if graph.nodes_of_kind(kind)}

    assert populated == {NodeKind.SERVICE, NodeKind.DATABASE, NodeKind.CACHE}


def test_the_edge_set_is_exactly_what_the_manifest_declares(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    # Arrange
    expected = (
        depends_on_pairs(services)
        | set(url_declarations(services))
        | set(host_declarations(services))
    )

    # Assert
    assert expected, "the demo manifest declares no dependencies at all"
    assert {(edge.caller, edge.upstream) for edge in graph.edges} == expected


def test_every_depends_on_pair_is_recorded_as_one(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    pairs = depends_on_pairs(services)

    assert pairs, "the demo manifest no longer uses depends_on"
    for caller, upstream in pairs:
        edge = graph.edge(caller, upstream)
        assert edge is not None, f"{caller} -> {upstream} was not ingested"
        assert EdgeSource.COMPOSE_DEPENDS_ON in edge.sources


def test_every_declared_url_keeps_its_scheme_and_port(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    declared = url_declarations(services)

    assert declared, "the demo manifest no longer declares a service URL"
    for (caller, upstream), (scheme, port) in declared.items():
        edge = graph.edge(caller, upstream)
        assert edge is not None, f"{caller} -> {upstream} was not ingested"
        assert edge.protocol == EdgeProtocol(scheme)
        assert edge.upstream_port == port
        assert EdgeSource.DECLARED_ENDPOINT in edge.sources


def test_every_declared_host_keeps_the_port_of_its_paired_variable(
    graph: TopologyGraph, services: dict[str, Any]
) -> None:
    declared = host_declarations(services)

    assert declared, "the demo manifest no longer declares a backing-store host"
    for (caller, upstream), port in declared.items():
        edge = graph.edge(caller, upstream)
        assert edge is not None, f"{caller} -> {upstream} was not ingested"
        assert edge.upstream_port == port
        assert EdgeSource.DECLARED_ENDPOINT in edge.sources


def test_a_backing_store_edge_takes_its_protocol_from_the_upstream_kind(
    graph: TopologyGraph,
) -> None:
    expected_protocol = {
        NodeKind.DATABASE: EdgeProtocol.POSTGRES,
        NodeKind.CACHE: EdgeProtocol.REDIS,
    }

    checked = 0
    for edge in graph.edges:
        kind = graph.node(edge.upstream).kind
        if kind not in expected_protocol:
            continue
        assert edge.protocol is expected_protocol[kind], edge
        checked += 1
    assert checked, "the demo has no backing-store edges left to check"


# --- Design section 7, written out rather than derived --------------------

#: The synchronous hops section 7 names, as (caller, upstream) pairs. The
#: document calls the dependencies "Postgres" and "Redis"; the manifest's
#: names for those containers are resolved from node kind, not hardcoded.
SECTION_7_SERVICE_HOPS = (("gateway", "orders"),)


def test_the_hops_design_section_7_names_are_all_present(graph: TopologyGraph) -> None:
    database = graph.nodes_of_kind(NodeKind.DATABASE)[0].name
    cache = graph.nodes_of_kind(NodeKind.CACHE)[0].name
    expected = [
        *SECTION_7_SERVICE_HOPS,
        ("orders", database),
        ("inventory", cache),
        # Section 7's Redis fallback for inventory is a Postgres read.
        ("inventory", database),
    ]

    missing = [pair for pair in expected if graph.edge(*pair) is None]
    assert missing == []


def test_the_asynchronous_hop_is_not_invented_from_the_manifest(
    graph: TopologyGraph,
) -> None:
    # `orders -> payments` runs over Redis Streams, so no manifest line names
    # payments as a dependency of orders. Static ingestion must report the
    # transport it can see and leave the logical hop to task 8's traces;
    # inventing it here would make the static graph unfalsifiable.
    cache = graph.nodes_of_kind(NodeKind.CACHE)[0].name

    assert graph.edge("orders", "payments") is None
    # Both halves of the transport are visible, which is what lets task 9
    # recognise the logical hop once traces supply it.
    assert graph.edge("orders", cache) is not None
    assert graph.edge("payments", cache) is not None
