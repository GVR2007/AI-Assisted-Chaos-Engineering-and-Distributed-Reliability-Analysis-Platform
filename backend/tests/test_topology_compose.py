"""Compose ingestion: what it derives, and what it refuses.

A manifest is external data. Every refusal here is a manifest the platform
must not turn into a half-correct topology, because a topology with a
missing or invented edge is how an experiment comes to fault the wrong thing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from chaos_platform.topology import (
    EdgeProtocol,
    EdgeSource,
    NodeKind,
    TopologyError,
)
from chaos_platform.topology.compose import (
    MAXIMUM_MANIFEST_BYTES,
    ingest_compose_document,
    ingest_compose_file,
)

TWO_SERVICES = """
services:
  gateway:
    build: .
    environment:
      APP_ORDERS_URL: http://orders:8000
  orders:
    build: .
"""


def test_a_url_environment_variable_naming_a_service_declares_an_edge() -> None:
    # Act
    graph = ingest_compose_document(TWO_SERVICES)

    # Assert
    edge = graph.edge("gateway", "orders")
    assert edge is not None
    assert edge.protocol is EdgeProtocol.HTTP
    assert edge.upstream_port == 8000
    assert edge.sources == frozenset({EdgeSource.DECLARED_ENDPOINT})


def test_a_service_configured_with_its_own_address_is_not_its_own_dependency() -> None:
    # Refusing this would make an ordinary manifest un-ingestable; inventing
    # a self-edge would make the graph cyclic for no reason.
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            environment:
              APP_PUBLIC_URL: http://gateway:8000
              APP_ADVERTISED_HOST: gateway
        """
    )

    assert graph.edges == ()


def test_a_url_pointing_outside_the_manifest_declares_nothing() -> None:
    # localhost and third-party hosts are not nodes of this topology.
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            environment:
              HEALTH_URL: http://localhost:8000/healthz
              STRIPE_URL: https://api.stripe.com
          orders:
            build: .
        """
    )

    assert graph.edges == ()


def test_a_host_variable_pairs_with_its_port_variable() -> None:
    graph = ingest_compose_document(
        """
        services:
          orders:
            build: .
            environment:
              APP_POSTGRES_HOST: db
              APP_POSTGRES_PORT: "5432"
          db:
            image: postgres:16-alpine
        """
    )

    edge = graph.edge("orders", "db")
    assert edge is not None
    assert edge.upstream_port == 5432
    # The protocol comes from what the upstream *is*, not from the variable name.
    assert edge.protocol is EdgeProtocol.POSTGRES


def test_a_host_variable_without_a_port_variable_still_declares_the_edge() -> None:
    graph = ingest_compose_document(
        """
        services:
          orders:
            build: .
            environment:
              APP_CACHE_HOST: cache
          cache:
            image: redis:7-alpine
        """
    )

    edge = graph.edge("orders", "cache")
    assert edge is not None
    assert edge.upstream_port is None
    assert edge.protocol is EdgeProtocol.REDIS


def test_a_port_variable_that_is_not_a_port_is_refused_not_dropped() -> None:
    document = """
    services:
      orders:
        build: .
        environment:
          APP_DB_HOST: db
          APP_DB_PORT: "not-a-number"
      db:
        image: postgres:16-alpine
    """

    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    assert "APP_DB_PORT" in str(raised.value)
    assert "not-a-number" in str(raised.value)


def test_a_port_variable_outside_the_tcp_range_is_refused() -> None:
    document = """
    services:
      orders:
        build: .
        environment:
          APP_DB_HOST: db
          APP_DB_PORT: "0"
      db:
        image: postgres:16-alpine
    """

    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    assert "APP_DB_PORT" in str(raised.value)


def test_depends_on_declares_an_edge_in_both_of_composes_spellings() -> None:
    short_form = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            depends_on: [orders]
          orders:
            build: .
        """
    )
    long_form = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            depends_on:
              orders:
                condition: service_started
          orders:
            build: .
        """
    )

    for graph in (short_form, long_form):
        edge = graph.edge("gateway", "orders")
        assert edge is not None
        assert edge.sources == frozenset({EdgeSource.COMPOSE_DEPENDS_ON})
        # Ordering says nothing about how the call is made.
        assert edge.protocol is None


def test_both_declarations_of_one_pair_become_one_edge_with_both_sources() -> None:
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            depends_on: [orders]
            environment:
              APP_ORDERS_URL: http://orders:8000
          orders:
            build: .
        """
    )

    assert len(graph.edges) == 1
    edge = graph.edge("gateway", "orders")
    assert edge is not None
    assert edge.sources == frozenset(
        {EdgeSource.COMPOSE_DEPENDS_ON, EdgeSource.DECLARED_ENDPOINT}
    )
    assert edge.protocol is EdgeProtocol.HTTP


def test_depends_on_an_undeclared_service_is_refused() -> None:
    document = """
    services:
      gateway:
        build: .
        depends_on: [ghost]
    """

    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    # The graph would refuse an edge to an unknown node anyway; the point of
    # the check at the manifest boundary is that it says which field named it.
    assert "service gateway: depends_on names 'ghost'" in str(raised.value)


def test_an_image_in_the_backing_store_table_sets_the_node_kind() -> None:
    graph = ingest_compose_document(
        """
        services:
          app:
            build: .
          db:
            image: postgres:16-alpine
          cache:
            image: docker.io/library/redis:7-alpine
        """
    )

    assert graph.node("app").kind is NodeKind.SERVICE
    assert graph.node("db").kind is NodeKind.DATABASE
    assert graph.node("cache").kind is NodeKind.CACHE


def test_an_unrecognised_image_is_a_service_and_keeps_its_image_recorded() -> None:
    graph = ingest_compose_document(
        """
        services:
          proxy:
            image: ghcr.io/shopify/toxiproxy:2.12.0
            container_name: chaos-demo-toxiproxy
        """
    )

    node = graph.node("proxy")
    assert node.kind is NodeKind.SERVICE
    assert node.image == "ghcr.io/shopify/toxiproxy:2.12.0"
    assert node.container_name == "chaos-demo-toxiproxy"


@pytest.mark.parametrize(
    ("value", "expected_host"),
    [
        pytest.param("${ORDERS_HOST:-orders}", "orders", id="colon-dash-default"),
        pytest.param("${ORDERS_HOST-orders}", "orders", id="dash-default"),
    ],
)
def test_an_interpolated_default_is_resolved_when_nothing_overrides_it(
    value: str, expected_host: str
) -> None:
    graph = ingest_compose_document(
        f"""
        services:
          gateway:
            build: .
            environment:
              APP_ORDERS_HOST: "{value}"
          {expected_host}:
            build: .
        """
    )

    assert graph.edge("gateway", expected_host) is not None


def test_a_supplied_environment_overrides_the_interpolated_default() -> None:
    document = """
    services:
      gateway:
        build: .
        environment:
          APP_ORDERS_HOST: "${ORDERS_HOST:-orders}"
      orders:
        build: .
      orders-canary:
        build: .
    """

    graph = ingest_compose_document(
        document, environment={"ORDERS_HOST": "orders-canary"}
    )

    assert graph.edge("gateway", "orders-canary") is not None
    assert graph.edge("gateway", "orders") is None


def test_a_required_interpolation_with_nothing_to_supply_it_is_refused() -> None:
    document = """
    services:
      gateway:
        build: .
        environment:
          APP_ORDERS_URL: "${ORDERS_URL:?must be set}"
    """

    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    assert "ORDERS_URL" in str(raised.value)
    assert "must be set" in str(raised.value)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("${ORDERS_HOST}", id="braced"),
        pytest.param("$ORDERS_HOST", id="bare"),
        pytest.param("${ORDERS_HOST:?must be set}", id="required-and-supplied"),
    ],
)
def test_a_plain_reference_takes_the_supplied_value(value: str) -> None:
    graph = ingest_compose_document(
        f"""
        services:
          gateway:
            build: .
            environment:
              APP_ORDERS_HOST: "{value}"
          orders:
            build: .
        """,
        environment={"ORDERS_HOST": "orders"},
    )

    assert graph.edge("gateway", "orders") is not None


@pytest.mark.parametrize(
    ("value", "supplied", "expected_edge"),
    [
        pytest.param("${USE_CANARY:+orders}", {"USE_CANARY": "1"}, True, id="colon-set"),
        pytest.param("${USE_CANARY:+orders}", {"USE_CANARY": ""}, False, id="colon-empty"),
        pytest.param("${USE_CANARY+orders}", {"USE_CANARY": ""}, True, id="plain-empty"),
        pytest.param("${USE_CANARY+orders}", {}, False, id="plain-unset"),
    ],
)
def test_an_alternate_interpolation_applies_only_when_its_variable_qualifies(
    value: str, supplied: dict[str, str], expected_edge: bool
) -> None:
    graph = ingest_compose_document(
        f"""
        services:
          gateway:
            build: .
            environment:
              APP_ORDERS_HOST: "{value}"
          orders:
            build: .
        """,
        environment=supplied,
    )

    assert (graph.edge("gateway", "orders") is not None) is expected_edge


def test_a_url_whose_port_is_not_a_number_is_refused() -> None:
    document = """
    services:
      gateway:
        build: .
        environment:
          APP_ORDERS_URL: http://orders:abc
      orders:
        build: .
    """

    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    assert "APP_ORDERS_URL" in str(raised.value)
    assert "abc" in str(raised.value)


def test_a_doubled_dollar_is_a_literal_dollar_not_an_interpolation() -> None:
    # Compose escapes with `$$`; the demo's healthcheck relies on it.
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            environment:
              APP_ORDERS_HOST: "$$ORDERS_HOST"
          orders:
            build: .
        """,
        environment={"ORDERS_HOST": "orders"},
    )

    assert graph.edges == ()


def test_environment_written_as_a_list_is_read_the_same_way() -> None:
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            environment:
              - APP_ORDERS_URL=http://orders:8000
              - APP_DEBUG
          orders:
            build: .
        """
    )

    edge = graph.edge("gateway", "orders")
    assert edge is not None
    assert edge.upstream_port == 8000


def test_an_environment_list_entry_is_filled_from_the_supplied_environment() -> None:
    graph = ingest_compose_document(
        """
        services:
          gateway:
            build: .
            environment:
              - APP_ORDERS_HOST
          orders:
            build: .
        """,
        environment={"APP_ORDERS_HOST": "orders"},
    )

    assert graph.edge("gateway", "orders") is not None


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param("[]", "mapping", id="document-is-a-list"),
        pytest.param("name: chaos-demo", "services", id="no-services-key"),
        pytest.param("services: []", "services", id="services-is-a-list"),
        pytest.param("services: {}", "no services", id="services-is-empty"),
        pytest.param("services:\n  gateway: 3", "gateway", id="service-is-not-a-map"),
        pytest.param(
            "services:\n  gateway:\n    depends_on: 7",
            "depends_on",
            id="depends-on-is-a-scalar",
        ),
        pytest.param(
            # A string is iterable, so letting it through would declare one
            # edge per character instead of refusing the manifest.
            "services:\n  gateway:\n    depends_on: orders\n  orders: {}",
            "depends_on",
            id="depends-on-is-a-bare-string",
        ),
        pytest.param(
            "services:\n  gateway:\n    environment: 7",
            "environment",
            id="environment-is-a-scalar",
        ),
        pytest.param(
            "services:\n  gateway:\n    depends_on: [gateway]",
            "depend on itself",
            id="self-dependency",
        ),
        pytest.param("services:\n  - gateway\n   bad: [", "YAML", id="unparseable"),
    ],
)
def test_a_malformed_manifest_is_refused_with_a_message_that_names_the_fault(
    document: str, expected: str
) -> None:
    with pytest.raises(TopologyError) as raised:
        ingest_compose_document(document)

    assert expected in str(raised.value)


def test_an_empty_document_is_refused() -> None:
    with pytest.raises(TopologyError) as raised:
        ingest_compose_document("")

    assert "empty" in str(raised.value)


def test_no_environment_value_is_copied_into_the_graph() -> None:
    # Ingestion reads credentials to find hostnames; it must not keep them.
    secret = "not-a-real-credential-0a1b2c"
    graph = ingest_compose_document(
        f"""
        services:
          orders:
            build: .
            environment:
              APP_CACHE_HOST: cache
              APP_CACHE_PASSWORD: {secret}
          cache:
            image: redis:7-alpine
        """
    )

    assert secret not in repr(graph)


def test_a_manifest_file_is_read_and_ingested(tmp_path: Path) -> None:
    manifest = tmp_path / "docker-compose.yml"
    manifest.write_text(TWO_SERVICES, encoding="utf-8")

    graph = ingest_compose_file(manifest)

    assert {node.name for node in graph.nodes} == {"gateway", "orders"}


def test_a_missing_manifest_file_is_refused_by_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope.yml"

    with pytest.raises(TopologyError) as raised:
        ingest_compose_file(missing)

    assert str(missing) in str(raised.value)


def test_a_manifest_path_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    # stat() succeeds on a directory, so the size check alone lets it through.
    with pytest.raises(TopologyError) as raised:
        ingest_compose_file(tmp_path)

    assert str(tmp_path) in str(raised.value)


def test_an_oversized_manifest_is_refused_before_it_is_parsed(tmp_path: Path) -> None:
    # YAML alias expansion turns a small file into a large object graph;
    # refusing by size keeps an untrusted manifest from exhausting memory.
    manifest = tmp_path / "docker-compose.yml"
    manifest.write_text("#" * (MAXIMUM_MANIFEST_BYTES + 1), encoding="utf-8")

    with pytest.raises(TopologyError) as raised:
        ingest_compose_file(manifest)

    assert str(MAXIMUM_MANIFEST_BYTES) in str(raised.value)


def test_a_manifest_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    manifest = tmp_path / "docker-compose.yml"
    manifest.write_bytes(b"services:\n  gateway:\n    image: \xff\xfe\n")

    with pytest.raises(TopologyError) as raised:
        ingest_compose_file(manifest)

    assert "UTF-8" in str(raised.value)
