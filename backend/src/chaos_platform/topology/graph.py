"""The service dependency graph, and what a node or an edge is allowed to be.

This module is deliberately free of any manifest format. A reader -- compose
today, Kubernetes later, trace-derived discovery in task 8 -- produces nodes
and edges; this decides whether they form a graph anyone may reason about.

Two rules carry most of the weight:

* **Every edge records where it came from.** Task 9 merges this static graph
  with the edges task 8 derives from spans, and an operator looking at a
  merged topology has to be able to ask "did anybody declare this, or did we
  only ever observe it?". An edge without provenance cannot answer.
* **Contradicting declarations are refused, never reconciled.** If one source
  says a hop speaks HTTP on 8000 and another says Postgres on 5432, the two
  are about different things and quietly keeping either one produces a
  topology that looks authoritative and is wrong.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Final, Iterable

#: TCP port numbers. 0 is reserved and never dialled, so a 0 in a manifest is
#: an unset variable that interpolated to nothing rather than a real port.
MINIMUM_PORT: Final = 1
MAXIMUM_PORT: Final = 65_535


class TopologyError(ValueError):
    """A topology was refused before anything could be built from it."""


class NodeKind(str, Enum):
    """What a component is, for the purposes of faulting and analysis.

    The three the design's demo needs. A service serves requests and is a
    fault target in its own right; a database and a cache are backing stores
    whose failure is expected to show up as degradation in their callers.
    """

    SERVICE = "service"
    DATABASE = "database"
    CACHE = "cache"


class EdgeProtocol(str, Enum):
    """What travels over an edge, when a declaration says so.

    Not every edge has one -- compose's ``depends_on`` declares an ordering
    and nothing about the wire -- so this is always optional on an edge.
    """

    HTTP = "http"
    HTTPS = "https"
    POSTGRES = "postgres"
    REDIS = "redis"


class EdgeSource(str, Enum):
    """Where the claim that an edge exists came from."""

    #: The caller's own configuration names the upstream: a URL or a host
    #: variable in its environment. The strongest static evidence there is,
    #: because it is the address the process actually dials.
    DECLARED_ENDPOINT = "declared_endpoint"
    #: Compose ``depends_on``. Real evidence, but weaker: it is a start-order
    #: constraint, and a service may be ordered after one it never calls.
    COMPOSE_DEPENDS_ON = "compose_depends_on"


@dataclass(frozen=True, slots=True)
class ServiceNode:
    """One component of the target application."""

    name: str
    kind: NodeKind
    #: The published image, when the manifest runs one. ``None`` for a
    #: component built from source, which is how first-party code reads.
    image: str | None = None
    #: The container the fault adapters will address, when the manifest
    #: pins one. Task 13's adapter needs a name, not a compose service.
    container_name: str | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise TopologyError("a topology node must have a name")


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """A declared dependency of one component on another."""

    caller: str
    upstream: str
    sources: frozenset[EdgeSource]
    protocol: EdgeProtocol | None = None
    upstream_port: int | None = None

    def __post_init__(self) -> None:
        if self.caller == self.upstream:
            raise TopologyError(f"{self.caller!r} cannot depend on itself")
        if not self.sources:
            raise TopologyError(
                f"{self.label}: an edge needs at least one source, so a"
                " merged topology can say where it came from"
            )
        port = self.upstream_port
        if port is not None and not MINIMUM_PORT <= port <= MAXIMUM_PORT:
            raise TopologyError(
                f"{self.label}: port {port} is outside"
                f" {MINIMUM_PORT}-{MAXIMUM_PORT}"
            )

    @property
    def pair(self) -> tuple[str, str]:
        return (self.caller, self.upstream)

    @property
    def label(self) -> str:
        return f"{self.caller} -> {self.upstream}"

    def merged_with(self, other: DependencyEdge) -> DependencyEdge:
        """Combine two declarations of the same pair into a new edge."""
        if self.pair != other.pair:
            raise TopologyError(
                f"{self.label} and {other.label} are different edges and"
                " cannot be merged"
            )
        return replace(
            self,
            sources=self.sources | other.sources,
            protocol=_agree(self, "protocol", self.protocol, other.protocol),
            upstream_port=_agree(
                self, "port", self.upstream_port, other.upstream_port
            ),
        )


def _agree[T](edge: DependencyEdge, field: str, left: T | None, right: T | None) -> T | None:
    """The one value both declarations support, or a refusal.

    A disagreement is a real inconsistency in the manifest, not noise to
    average away: picking a side would hide it for as long as the topology
    is only ever read, and surface it as a fault aimed at the wrong port.
    """
    if left is None:
        return right
    if right is None or left == right:
        return left
    raise TopologyError(
        f"{edge.label}: declared with {field} {_name_of(left)} and"
        f" {field} {_name_of(right)}"
    )


def _name_of(value: object) -> str:
    return value.value if isinstance(value, Enum) else str(value)


@dataclass(frozen=True, slots=True)
class TopologyGraph:
    """A validated dependency graph.

    Construct one with :func:`build_topology` unless the inputs are already
    merged and unique: the constructor validates, it does not repair.
    """

    nodes: tuple[ServiceNode, ...]
    edges: tuple[DependencyEdge, ...]

    def __post_init__(self) -> None:
        self._refuse_repeats(
            [node.name for node in self.nodes], "a component named"
        )
        self._refuse_repeats([edge.label for edge in self.edges], "an edge")
        known = {node.name for node in self.nodes}
        for edge in self.edges:
            unknown = {edge.caller, edge.upstream} - known
            if unknown:
                raise TopologyError(
                    f"{edge.label}: {', '.join(sorted(unknown))} is not a"
                    " component of this topology"
                )

    @staticmethod
    def _refuse_repeats(labels: list[str], description: str) -> None:
        seen: set[str] = set()
        for label in labels:
            if label in seen:
                raise TopologyError(
                    f"{description} {label} appears more than once"
                )
            seen.add(label)

    def node(self, name: str) -> ServiceNode:
        """The node with this name, or a refusal naming it."""
        for node in self.nodes:
            if node.name == name:
                return node
        raise TopologyError(f"{name!r} is not a component of this topology")

    def nodes_of_kind(self, kind: NodeKind) -> tuple[ServiceNode, ...]:
        return tuple(node for node in self.nodes if node.kind is kind)

    def edges_from(self, caller: str) -> tuple[DependencyEdge, ...]:
        return tuple(edge for edge in self.edges if edge.caller == caller)

    def edge(self, caller: str, upstream: str) -> DependencyEdge | None:
        """The edge for this pair, or ``None`` when nothing declared one."""
        for candidate in self.edges:
            if candidate.pair == (caller, upstream):
                return candidate
        return None


def build_topology(
    nodes: Iterable[ServiceNode], edges: Iterable[DependencyEdge]
) -> TopologyGraph:
    """Merge repeated edges, order everything, and validate the result.

    Ordering is by name so two ingestions of one manifest compare equal;
    dictionary order would otherwise leak the reader's traversal into the
    graph and make a diff of two topologies unreadable.
    """
    merged: dict[tuple[str, str], DependencyEdge] = {}
    for edge in edges:
        existing = merged.get(edge.pair)
        merged[edge.pair] = edge if existing is None else existing.merged_with(edge)
    return TopologyGraph(
        nodes=tuple(sorted(nodes, key=lambda node: node.name)),
        edges=tuple(merged[pair] for pair in sorted(merged)),
    )
