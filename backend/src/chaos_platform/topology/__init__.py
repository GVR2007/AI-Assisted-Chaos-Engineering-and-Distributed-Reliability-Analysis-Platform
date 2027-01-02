"""The target application's service dependency graph.

:mod:`.graph` holds the model and its invariants; :mod:`.compose` is the
static reader that builds one from a Docker Compose manifest. Task 8's
trace-derived discovery and task 9's merge add further sources against the
same model, which is why nothing format-specific lives in it.
"""

from .graph import (
    DependencyEdge,
    EdgeProtocol,
    EdgeSource,
    NodeKind,
    ServiceNode,
    TopologyError,
    TopologyGraph,
    build_topology,
)

__all__ = [
    "DependencyEdge",
    "EdgeProtocol",
    "EdgeSource",
    "NodeKind",
    "ServiceNode",
    "TopologyError",
    "TopologyGraph",
    "build_topology",
]
