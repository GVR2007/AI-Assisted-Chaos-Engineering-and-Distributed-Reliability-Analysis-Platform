"""Static topology ingestion from a Docker Compose manifest.

**Why the manifest, and not the demo application's own Python.**
``demo_app.topology`` declares the demo's edges directly, and reading it
would be easier and exact -- for the demo. It would also make the platform
able to build a topology only for target applications it can import, which
is not a property a chaos platform may have: the target runs in its own
containers, in its own language, and the only thing it reliably publishes is
its deployment metadata. So ingestion reads the manifest, the same artefact
it would read for any other target, and the demo gets no private channel.
The demo's own declaration stays useful as an oracle in its own test suite.

**Two declarations, kept apart.** A compose manifest says a service depends
on another in two different ways, and they are not the same claim:

* ``depends_on`` is a start-order constraint. It proves somebody thought the
  upstream had to be running first; it does not prove a call is ever made,
  and it says nothing about the protocol.
* an endpoint in the service's own ``environment`` -- a URL, or a ``*_HOST``
  variable naming another service -- is the address the process dials. It
  carries the protocol and the port.

Both are ingested, each tagged with its :class:`~.graph.EdgeSource`, and
merged per pair. Using only one would lose real edges (a service configured
with a URL but no ``depends_on``) or real detail (the protocol). Task 8 adds
trace-derived edges as a third source and task 9 merges all of them, which
is why provenance is recorded rather than flattened away.

**What is deliberately not inferred.** An asynchronous hop -- the demo's
``orders -> payments`` over Redis Streams -- appears in no manifest line. The
manifest shows both services talking to Redis, and that is what is ingested.
Guessing the logical hop from two coincident Redis edges would put an edge
in the graph that no declaration supports.

**Environment values are read, never kept.** A service's environment holds
its credentials. They are scanned for hostnames and discarded; nothing but a
resolved host name, a port number and a protocol reaches the graph.

A Kubernetes reader belongs beside this one and produces the same
:class:`~.graph.TopologyGraph`; nothing in the model is compose-shaped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Mapping
from urllib.parse import urlsplit

import yaml

from .graph import (
    MAXIMUM_PORT,
    MINIMUM_PORT,
    DependencyEdge,
    EdgeProtocol,
    EdgeSource,
    NodeKind,
    ServiceNode,
    TopologyError,
    TopologyGraph,
    build_topology,
)

#: A compose file is configuration, not data. The largest in this repository
#: is under 6 KiB, so a megabyte is generous by two orders of magnitude while
#: still refusing a file crafted to make YAML alias expansion exhaust memory
#: before any of the validation below gets a chance to run.
MAXIMUM_MANIFEST_BYTES: Final = 1_048_576

SERVICES_KEY: Final = "services"
#: The conventional spelling of a dependency's address across the ecosystem
#: (``PGHOST``, ``REDIS_HOST``, ``DEMO_POSTGRES_HOST``). A variable whose
#: name ends this way and whose value names another service in the same
#: manifest is that service's declared address.
HOST_SUFFIX: Final = "_HOST"
#: Its companion. ``X_HOST`` pairs with ``X_PORT`` and with nothing else, so
#: no port is ever attached to the wrong edge.
PORT_SUFFIX: Final = "_PORT"


@dataclass(frozen=True, slots=True)
class BackingService:
    """What a published image is, and how a caller talks to it."""

    kind: NodeKind
    protocol: EdgeProtocol


#: The exception list, read like the fault catalog: anything absent is a
#: service. Only the two backing stores design section 7 specifies are here.
#: Adding a row is a deliberate change, not something a new image does by
#: arriving -- and misclassifying one would put a fault adapter's idea of a
#: "service" on a datastore.
BACKING_SERVICES: Final[Mapping[str, BackingService]] = MappingProxyType(
    {
        "postgres": BackingService(NodeKind.DATABASE, EdgeProtocol.POSTGRES),
        "redis": BackingService(NodeKind.CACHE, EdgeProtocol.REDIS),
    }
)

#: URL schemes a declared endpoint may use. An unlisted scheme still yields
#: an edge -- the host named a real service -- but with no protocol, because
#: guessing one is worse than admitting the manifest did not say.
SCHEME_PROTOCOLS: Final[Mapping[str, EdgeProtocol]] = MappingProxyType(
    {
        "http": EdgeProtocol.HTTP,
        "https": EdgeProtocol.HTTPS,
        "postgres": EdgeProtocol.POSTGRES,
        "postgresql": EdgeProtocol.POSTGRES,
        "redis": EdgeProtocol.REDIS,
        "rediss": EdgeProtocol.REDIS,
    }
)

#: Compose interpolation: ``$$`` (an escaped dollar), ``${NAME[op]word}`` and
#: bare ``$NAME``. Nested expressions are not supported and are left as they
#: stand, where they simply fail to match a service name.
_INTERPOLATION: Final = re.compile(
    r"\$(?:"
    r"(?P<escaped>\$)"
    r"|\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:(?P<operator>:-|-|:\?|\?|:\+|\+)(?P<argument>[^}]*))?\}"
    r"|(?P<bare>[A-Za-z_][A-Za-z0-9_]*)"
    r")"
)


def ingest_compose_file(
    path: Path, *, environment: Mapping[str, str] | None = None
) -> TopologyGraph:
    """Build the topology declared by one compose manifest on disk."""
    return ingest_compose_document(_read_manifest(path), environment=environment)


def ingest_compose_document(
    document: str, *, environment: Mapping[str, str] | None = None
) -> TopologyGraph:
    """Build the topology declared by one compose manifest's text.

    ``environment`` stands in for the shell compose would interpolate from.
    It defaults to nothing rather than to ``os.environ``: a topology must not
    change because of what happens to be exported in the process that reads
    it.
    """
    services = _services_of(_parse(document))
    nodes = {name: _node_for(name, service) for name, service in services.items()}
    edges: list[DependencyEdge] = []
    for name, service in services.items():
        edges.extend(_ordering_edges(name, service, nodes))
        resolved = _environment_of(name, service, environment or {})
        edges.extend(_endpoint_edges(name, resolved, nodes))
    return build_topology(nodes.values(), edges)


def _read_manifest(path: Path) -> str:
    """Read the file, refusing anything that is not a small UTF-8 text."""
    try:
        size = path.stat().st_size
    except OSError as error:
        raise TopologyError(f"cannot read the manifest {path}: {error}") from error
    if size > MAXIMUM_MANIFEST_BYTES:
        raise TopologyError(
            f"the manifest {path} is {size} bytes, over the"
            f" {MAXIMUM_MANIFEST_BYTES} byte limit"
        )
    try:
        return path.read_bytes().decode("utf-8")
    except OSError as error:
        # stat() succeeded and the read did not: a directory, or a file
        # that went away between the two calls.
        raise TopologyError(f"cannot read the manifest {path}: {error}") from error
    except UnicodeDecodeError as error:
        raise TopologyError(f"the manifest {path} is not UTF-8: {error}") from error


def _parse(document: str) -> Mapping[str, Any]:
    """Parse the manifest text, trusting nothing about its shape."""
    try:
        parsed = yaml.safe_load(document)
    except yaml.YAMLError as error:
        raise TopologyError(f"the manifest is not valid YAML: {error}") from error
    if parsed is None:
        raise TopologyError("the manifest is empty")
    if not isinstance(parsed, Mapping):
        raise TopologyError(
            f"a compose manifest must be a mapping, not {type(parsed).__name__}"
        )
    return parsed


def _services_of(document: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    """The ``services`` block, with every entry checked."""
    if SERVICES_KEY not in document:
        raise TopologyError(f"the manifest has no {SERVICES_KEY!r} key")
    services = document[SERVICES_KEY]
    if not isinstance(services, Mapping):
        raise TopologyError(
            f"{SERVICES_KEY} must be a mapping, not {type(services).__name__}"
        )
    if not services:
        raise TopologyError("the manifest declares no services")
    for name, service in services.items():
        if not isinstance(service, Mapping):
            raise TopologyError(
                f"service {name}: must be a mapping, not {type(service).__name__}"
            )
    return {str(name): service for name, service in services.items()}


def _node_for(name: str, service: Mapping[str, Any]) -> ServiceNode:
    """Classify one compose service."""
    image = service.get("image")
    backing = _backing_service(image)
    return ServiceNode(
        name=name,
        kind=NodeKind.SERVICE if backing is None else backing.kind,
        image=None if image is None else str(image),
        container_name=_optional_text(service.get("container_name")),
    )


def _optional_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _backing_service(image: Any) -> BackingService | None:
    """The backing-store row for an image reference, if there is one."""
    if image is None:
        return None
    # `registry/namespace/repository:tag` or `...@sha256:...`; the
    # repository alone decides, so a private mirror of redis still reads
    # as a cache.
    repository = str(image).split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]
    return BACKING_SERVICES.get(repository.lower())


def _ordering_edges(
    name: str, service: Mapping[str, Any], nodes: Mapping[str, ServiceNode]
) -> list[DependencyEdge]:
    """Edges from ``depends_on``, in either of compose's two spellings."""
    declared = service.get("depends_on", ())
    if isinstance(declared, str) or not isinstance(declared, (Mapping, list, tuple)):
        raise TopologyError(
            f"service {name}: depends_on must be a list or a mapping,"
            f" not {type(declared).__name__}"
        )
    edges = []
    for upstream in declared:
        target = str(upstream)
        if target not in nodes:
            raise TopologyError(
                f"service {name}: depends_on names {target!r}, which the"
                " manifest does not declare"
            )
        edges.append(
            DependencyEdge(
                caller=name,
                upstream=target,
                sources=frozenset({EdgeSource.COMPOSE_DEPENDS_ON}),
            )
        )
    return edges


def _environment_of(
    name: str, service: Mapping[str, Any], environment: Mapping[str, str]
) -> Mapping[str, str]:
    """The service's environment, as a mapping with interpolation resolved.

    Compose accepts a mapping or a list of ``KEY=VALUE``; a list entry with
    no ``=`` is passed through from the shell, so it is resolved from
    ``environment`` and dropped when nothing supplies it.
    """
    declared = service.get("environment", {})
    if isinstance(declared, Mapping):
        pairs = [(str(key), str(value)) for key, value in declared.items()]
    elif isinstance(declared, (list, tuple)):
        pairs = [_split_assignment(str(entry), environment) for entry in declared]
    else:
        raise TopologyError(
            f"service {name}: environment must be a mapping or a list,"
            f" not {type(declared).__name__}"
        )
    return {
        key: _interpolate(name, key, value, environment)
        for key, value in pairs
        if value is not None
    }


def _split_assignment(
    entry: str, environment: Mapping[str, str]
) -> tuple[str, str | None]:
    key, separator, value = entry.partition("=")
    if separator:
        return (key, value)
    return (key, environment.get(key))


def _interpolate(
    service: str, key: str, value: str, environment: Mapping[str, str]
) -> str:
    """Resolve compose's ``${...}`` forms against ``environment``."""

    def resolve(match: re.Match[str]) -> str:
        if match["escaped"]:
            return "$"
        name = match["braced"] or match["bare"]
        current = environment.get(name)
        operator, argument = match["operator"], match["argument"] or ""
        present = current is not None
        non_empty = bool(current)
        if operator in (":-", "-"):
            return current if (non_empty if operator == ":-" else present) else argument
        if operator in (":+", "+"):
            return argument if (non_empty if operator == ":+" else present) else ""
        if operator in (":?", "?") and not (non_empty if operator == ":?" else present):
            raise TopologyError(
                f"service {service}: {key} needs ${name}, which is not set:"
                f" {argument}"
            )
        return current or ""

    return _INTERPOLATION.sub(resolve, value)


def _endpoint_edges(
    name: str, environment: Mapping[str, str], nodes: Mapping[str, ServiceNode]
) -> list[DependencyEdge]:
    """Edges from the caller's own configured addresses."""
    edges = []
    for key, value in environment.items():
        endpoint = _url_endpoint(name, key, value, nodes) or _host_endpoint(
            name, key, value, environment, nodes
        )
        if endpoint is None:
            continue
        upstream, protocol, port = endpoint
        # A service configured with its own address -- a public base URL, a
        # self-registration hostname -- is ordinary, and is not a dependency.
        if upstream == name:
            continue
        edges.append(
            DependencyEdge(
                caller=name,
                upstream=upstream,
                sources=frozenset({EdgeSource.DECLARED_ENDPOINT}),
                protocol=protocol,
                upstream_port=port,
            )
        )
    return edges


#: An endpoint, once recognised: upstream service, protocol, port.
type _Endpoint = tuple[str, EdgeProtocol | None, int | None]


def _url_endpoint(
    service: str, key: str, value: str, nodes: Mapping[str, ServiceNode]
) -> _Endpoint | None:
    """Read ``scheme://host[:port]`` pointing at another service."""
    if "://" not in value:
        return None
    try:
        split = urlsplit(value)
        port = split.port
    except ValueError as error:
        raise TopologyError(
            f"service {service}: {key} is not a usable URL: {error}"
        ) from error
    if split.hostname is None or split.hostname not in nodes:
        return None
    return (split.hostname, SCHEME_PROTOCOLS.get(split.scheme), port)


def _host_endpoint(
    service: str,
    key: str,
    value: str,
    environment: Mapping[str, str],
    nodes: Mapping[str, ServiceNode],
) -> _Endpoint | None:
    """Read a ``*_HOST`` variable naming another service, with its ``*_PORT``."""
    if not key.endswith(HOST_SUFFIX) or value not in nodes:
        return None
    port_key = key[: -len(HOST_SUFFIX)] + PORT_SUFFIX
    port = _port(service, port_key, environment.get(port_key))
    backing = _backing_service(nodes[value].image)
    return (value, None if backing is None else backing.protocol, port)


def _port(service: str, key: str, value: str | None) -> int | None:
    """Parse a port variable, refusing anything that is not one."""
    if value is None or value == "":
        return None
    try:
        port = int(value)
    except ValueError as error:
        raise TopologyError(
            f"service {service}: {key} is {value!r}, which is not a port number"
        ) from error
    # Range is enforced by DependencyEdge; naming the variable here is what
    # makes the refusal actionable.
    if not MINIMUM_PORT <= port <= MAXIMUM_PORT:
        raise TopologyError(
            f"service {service}: {key} is {value!r}, outside"
            f" {MINIMUM_PORT}-{MAXIMUM_PORT}"
        )
    return port
