"""The topology model's own invariants, independent of any manifest reader.

Task 8 discovers edges from traces and task 9 merges the two sources, so the
model has to be able to say *where* an edge came from and has to refuse, not
reconcile, two declarations that disagree. Silently picking one would make a
merged topology unfalsifiable.
"""

from __future__ import annotations

import dataclasses

import pytest

from chaos_platform.topology import (
    DependencyEdge,
    EdgeProtocol,
    EdgeSource,
    NodeKind,
    ServiceNode,
    TopologyError,
    TopologyGraph,
    build_topology,
)

DEPENDS_ON = frozenset({EdgeSource.COMPOSE_DEPENDS_ON})
DECLARED = frozenset({EdgeSource.DECLARED_ENDPOINT})


def service(name: str) -> ServiceNode:
    return ServiceNode(name=name, kind=NodeKind.SERVICE)


def test_a_node_without_a_name_is_refused() -> None:
    # An unnamed node cannot be addressed by a fault adapter or an edge.
    with pytest.raises(TopologyError) as raised:
        ServiceNode(name="", kind=NodeKind.SERVICE)

    assert "must have a name" in str(raised.value)


def test_an_edge_without_a_source_is_refused() -> None:
    # An edge nobody declared is an edge nobody can defend in a review.
    with pytest.raises(TopologyError) as raised:
        DependencyEdge(caller="gateway", upstream="orders", sources=frozenset())

    assert "gateway -> orders" in str(raised.value)
    assert "at least one source" in str(raised.value)


def test_an_edge_may_not_point_at_its_own_caller() -> None:
    with pytest.raises(TopologyError) as raised:
        DependencyEdge(caller="orders", upstream="orders", sources=DEPENDS_ON)

    assert "orders" in str(raised.value)
    assert "depend on itself" in str(raised.value)


def test_an_edge_port_outside_the_tcp_range_is_refused() -> None:
    with pytest.raises(TopologyError) as raised:
        DependencyEdge(
            caller="orders",
            upstream="demo-postgres",
            sources=DECLARED,
            upstream_port=70_000,
        )

    assert "70000" in str(raised.value)
    assert "orders -> demo-postgres" in str(raised.value)


def test_an_edge_is_frozen() -> None:
    edge = DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON)

    with pytest.raises(dataclasses.FrozenInstanceError):
        edge.caller = "payments"  # type: ignore[misc]


def test_merging_two_declarations_of_one_pair_unions_sources_and_keeps_detail() -> None:
    # Arrange: compose `depends_on` knows the pair; the endpoint knows how.
    ordering = DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON)
    endpoint = DependencyEdge(
        caller="gateway",
        upstream="orders",
        sources=DECLARED,
        protocol=EdgeProtocol.HTTP,
        upstream_port=8000,
    )

    # Act
    merged = ordering.merged_with(endpoint)

    # Assert
    assert merged.sources == DEPENDS_ON | DECLARED
    assert merged.protocol is EdgeProtocol.HTTP
    assert merged.upstream_port == 8000
    # The originals are untouched: merging returns a new edge.
    assert ordering.protocol is None
    assert endpoint.sources == DECLARED


def test_merging_is_refused_across_different_pairs() -> None:
    first = DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON)
    second = DependencyEdge(caller="orders", upstream="inventory", sources=DEPENDS_ON)

    with pytest.raises(TopologyError) as raised:
        first.merged_with(second)

    assert "gateway -> orders" in str(raised.value)
    assert "orders -> inventory" in str(raised.value)


def test_merging_is_refused_when_the_two_declarations_name_different_protocols() -> None:
    http = DependencyEdge(
        caller="orders", upstream="cache", sources=DECLARED, protocol=EdgeProtocol.HTTP
    )
    redis = DependencyEdge(
        caller="orders", upstream="cache", sources=DECLARED, protocol=EdgeProtocol.REDIS
    )

    with pytest.raises(TopologyError) as raised:
        http.merged_with(redis)

    assert "protocol" in str(raised.value)
    assert "http" in str(raised.value)
    assert "redis" in str(raised.value)


def test_merging_is_refused_when_the_two_declarations_name_different_ports() -> None:
    first = DependencyEdge(
        caller="orders", upstream="demo-postgres", sources=DECLARED, upstream_port=5432
    )
    second = DependencyEdge(
        caller="orders", upstream="demo-postgres", sources=DECLARED, upstream_port=5433
    )

    with pytest.raises(TopologyError) as raised:
        first.merged_with(second)

    assert "port" in str(raised.value)
    assert "5432" in str(raised.value)
    assert "5433" in str(raised.value)


def test_a_graph_refuses_an_edge_whose_caller_is_not_a_node() -> None:
    with pytest.raises(TopologyError) as raised:
        TopologyGraph(
            nodes=(service("orders"),),
            edges=(
                DependencyEdge(
                    caller="ghost", upstream="orders", sources=DEPENDS_ON
                ),
            ),
        )

    assert "ghost" in str(raised.value)


def test_a_graph_refuses_an_edge_whose_upstream_is_not_a_node() -> None:
    with pytest.raises(TopologyError) as raised:
        TopologyGraph(
            nodes=(service("orders"),),
            edges=(
                DependencyEdge(
                    caller="orders", upstream="ghost", sources=DEPENDS_ON
                ),
            ),
        )

    assert "ghost" in str(raised.value)


def test_a_graph_refuses_two_nodes_with_the_same_name() -> None:
    with pytest.raises(TopologyError) as raised:
        TopologyGraph(nodes=(service("orders"), service("orders")), edges=())

    assert "orders" in str(raised.value)
    assert "more than once" in str(raised.value)


def test_a_graph_refuses_two_unmerged_edges_for_the_same_pair() -> None:
    # Two rows for one pair would make "is there an edge?" ambiguous.
    pair = DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON)

    with pytest.raises(TopologyError) as raised:
        TopologyGraph(
            nodes=(service("gateway"), service("orders")), edges=(pair, pair)
        )

    assert "gateway -> orders" in str(raised.value)
    assert "more than once" in str(raised.value)


def test_building_merges_repeated_pairs_and_orders_the_result() -> None:
    # Arrange: deliberately out of order, with one pair declared twice.
    nodes = (service("orders"), service("gateway"), service("inventory"))
    edges = (
        DependencyEdge(caller="orders", upstream="inventory", sources=DEPENDS_ON),
        DependencyEdge(
            caller="gateway",
            upstream="orders",
            sources=DECLARED,
            protocol=EdgeProtocol.HTTP,
        ),
        DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON),
    )

    # Act
    graph = build_topology(nodes, edges)

    # Assert
    assert [n.name for n in graph.nodes] == ["gateway", "inventory", "orders"]
    assert [(e.caller, e.upstream) for e in graph.edges] == [
        ("gateway", "orders"),
        ("orders", "inventory"),
    ]
    gateway_edge = graph.edge("gateway", "orders")
    assert gateway_edge is not None
    assert gateway_edge.sources == DECLARED | DEPENDS_ON
    assert gateway_edge.protocol is EdgeProtocol.HTTP


def test_nodes_of_kind_selects_only_that_kind() -> None:
    graph = build_topology(
        (
            service("orders"),
            ServiceNode(name="demo-redis", kind=NodeKind.CACHE),
            ServiceNode(name="demo-postgres", kind=NodeKind.DATABASE),
        ),
        (),
    )

    assert [n.name for n in graph.nodes_of_kind(NodeKind.CACHE)] == ["demo-redis"]
    assert [n.name for n in graph.nodes_of_kind(NodeKind.DATABASE)] == [
        "demo-postgres"
    ]
    assert [n.name for n in graph.nodes_of_kind(NodeKind.SERVICE)] == ["orders"]


def test_edges_from_returns_only_the_named_callers_edges() -> None:
    graph = build_topology(
        (service("gateway"), service("orders"), service("inventory")),
        (
            DependencyEdge(caller="gateway", upstream="orders", sources=DEPENDS_ON),
            DependencyEdge(caller="orders", upstream="inventory", sources=DEPENDS_ON),
        ),
    )

    assert [e.upstream for e in graph.edges_from("orders")] == ["inventory"]
    assert graph.edges_from("inventory") == ()


def test_edge_is_none_for_a_pair_nothing_declared() -> None:
    graph = build_topology((service("gateway"), service("orders")), ())

    assert graph.edge("gateway", "orders") is None


def test_node_raises_a_named_error_for_an_unknown_service() -> None:
    graph = build_topology((service("gateway"),), ())

    assert graph.node("gateway").kind is NodeKind.SERVICE
    with pytest.raises(TopologyError) as raised:
        graph.node("orders")

    assert "orders" in str(raised.value)
