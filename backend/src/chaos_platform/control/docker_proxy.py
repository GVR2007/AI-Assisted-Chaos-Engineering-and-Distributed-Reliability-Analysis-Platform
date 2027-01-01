"""A Docker socket proxy that exposes only what the fault adapters need.

Handing a container the Docker socket is equivalent to handing it root on the
host: anything that can talk to the socket can create a privileged container
and mount the host filesystem into it. The fault adapters need a small,
specific set of operations, so this proxy admits exactly those and refuses
everything else.

The rule is an **allowlist of (method, path)**, not a blocklist of dangerous
ones. A blocklist has to anticipate every way in, and the Docker API keeps
adding them -- ``/exec``, ``/containers/create``, ``/build``, ``/commit``,
``/images/load``, each a route to the same place. An allowlist only has to
anticipate what the adapters legitimately do.

Create and exec are named in the task because they are the two that turn
read access into arbitrary code execution on the host. They are not special
cases here: they are simply absent from the allowlist, like everything else.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

LOGGER: Final = logging.getLogger(__name__)

#: The Docker Engine API version this proxy speaks. Paths may arrive with or
#: without the version prefix, and both are normalised before matching, so a
#: versioned path cannot slip past a rule written for an unversioned one.
VERSION_PREFIX = re.compile(r"^/v\d+\.\d+")

GET: Final = "GET"
POST: Final = "POST"

#: A container id or name, as Docker accepts it. Deliberately strict: no
#: slash, no dot segment, so a crafted id cannot walk the path to another
#: endpoint -- the trick that turns /containers/{id}/stop into /exec.
CONTAINER_ID: Final = r"[A-Za-z0-9][A-Za-z0-9_.-]*"


@dataclass(frozen=True, slots=True)
class Operation:
    """One permitted Docker API call."""

    method: str
    pattern: re.Pattern[str]
    summary: str
    needed_by: str


def _operation(method: str, path_regex: str, summary: str, needed_by: str) -> Operation:
    return Operation(
        method=method,
        pattern=re.compile(f"^{path_regex}$"),
        summary=summary,
        needed_by=needed_by,
    )


#: Everything the fault adapters need, and nothing else. Each entry names the
#: adapter that needs it, so an operation whose adapter is gone can be found
#: and removed rather than accumulating.
ALLOWED_OPERATIONS: Final[tuple[Operation, ...]] = (
    _operation(
        GET,
        r"/_ping",
        "liveness of the daemon",
        "health checks",
    ),
    _operation(
        GET,
        r"/containers/json",
        "list containers, to resolve a target name to an id",
        "every adapter",
    ),
    _operation(
        GET,
        rf"/containers/{CONTAINER_ID}/json",
        "inspect one container, to read its current limits before changing them",
        "cpu and memory contention",
    ),
    _operation(
        GET,
        rf"/containers/{CONTAINER_ID}/stats",
        "read resource usage",
        "cpu and memory contention",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/pause",
        "pause a container",
        "temporary unavailability",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/unpause",
        "resume a paused container -- the inverse, so a fault can be undone",
        "temporary unavailability",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/kill",
        "signal a container",
        "service termination",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/stop",
        "stop a container",
        "service termination",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/start",
        "start a stopped container -- the inverse of termination",
        "service termination",
    ),
    _operation(
        POST,
        rf"/containers/{CONTAINER_ID}/update",
        "change cpu quota or memory limit, and restore them afterwards",
        "cpu and memory contention",
    ),
)


class DockerOperationRefused(PermissionError):
    """The proxy will not forward this request."""

    def __init__(self, method: str, path: str) -> None:
        super().__init__(
            f"{method} {path} is not an operation the fault adapters need,"
            " so the socket proxy does not forward it"
        )
        self.method = method
        self.path = path


def strip_version(path: str) -> str:
    """Remove the API version prefix, keeping the query string.

    What is forwarded: one allowlist rule then serves every API version,
    while the operation still receives the arguments it was given.
    """
    return VERSION_PREFIX.sub("", path) or "/"


def normalise_path(path: str) -> str:
    """Strip the API version prefix and any query string.

    What is *matched*: neither the version nor the query may change which
    rule applies.
    """
    without_query = path.split("?", 1)[0]
    return VERSION_PREFIX.sub("", without_query) or "/"


def permitted_operation(method: str, path: str) -> Operation | None:
    """The allowlist entry matching this call, or ``None``."""
    normalised = normalise_path(path)
    upper = method.upper()
    for operation in ALLOWED_OPERATIONS:
        if operation.method == upper and operation.pattern.match(normalised):
            return operation
    return None


def is_permitted(method: str, path: str) -> bool:
    """Whether the proxy would forward this call."""
    return permitted_operation(method, path) is not None


Forwarder = Callable[[str, str, bytes | None], object]


class DockerSocketProxy:
    """Forwards permitted Docker calls and refuses the rest.

    The forwarder is injected, so the policy is testable without a daemon and
    so the thing that actually touches the socket is a single, small,
    replaceable object.
    """

    def __init__(self, forwarder: Forwarder) -> None:
        self._forwarder = forwarder
        self.refusals: list[tuple[str, str]] = []

    def request(self, method: str, path: str, body: bytes | None = None) -> object:
        """Forward ``method path``, or raise :class:`DockerOperationRefused`.

        The path is *matched* with its version prefix and query string
        removed, so neither can change which rule applies. It is *forwarded*
        with the query intact, because the query carries arguments the
        operation needs -- ``/kill?signal=SIGTERM`` without its query is a
        SIGKILL, which would make a severity-3 fault behave like a
        severity-5 one. Only the version prefix is stripped, so one rule
        serves every API version.
        """
        operation = permitted_operation(method, path)
        if operation is None:
            self.refusals.append((method.upper(), path))
            LOGGER.warning(
                "socket proxy refused %s %s", method.upper(), normalise_path(path)
            )
            raise DockerOperationRefused(method.upper(), path)
        return self._forwarder(method.upper(), strip_version(path), body)
