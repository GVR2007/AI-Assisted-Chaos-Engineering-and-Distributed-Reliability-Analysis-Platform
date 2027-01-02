"""What may be a fault target, and what may never be one.

Design section 9 requires two things of this list, and they are different
requirements:

* the adapter accepts **only targets on the demo-app allowlist**; and
* the platform's own containers **can never be a fault target** -- "enforced
  both in the policy validator and in the adapter allowlist, so a policy
  misconfiguration alone cannot reach them".

So a platform container is refused with its own error rather than folding
into "unknown target". The two cases mean different things to an operator:
one is a typo, the other is an attempt to fault the system doing the
faulting, and a run that conflated them would report the wrong cause.

This module is the single source both enforcement points read. Two copies of
a target list is how a value comes to be right in one place and wrong in the
other -- the defect filed as issue #18 and fixed in #22.
"""

from __future__ import annotations

from typing import Final

#: Compose service names of the demo application, from demo/docker-compose.yml.
#: A service-scoped experiment names one of these.
DEMO_APP_SERVICES: Final[frozenset[str]] = frozenset(
    {
        "gateway",
        "orders",
        "inventory",
        "payments",
        "demo-postgres",
        "demo-redis",
    }
)

#: Container names of the demo application. A container-scoped experiment
#: names one of these. Kept explicit rather than derived from a prefix: a
#: prefix rule would admit any container somebody chose to name that way.
DEMO_APP_CONTAINERS: Final[frozenset[str]] = frozenset(
    {
        "chaos-demo-gateway",
        "chaos-demo-orders",
        "chaos-demo-inventory",
        "chaos-demo-payments",
        "chaos-demo-postgres",
        "chaos-demo-redis",
    }
)

#: Demo containers that exist but are deliberately **not** fault targets.
#: They are part of the demo stack, so their absence from the allowlist above
#: looks like an oversight unless it is written down:
#:
#: * the Collector and Prometheus (task 5) carry the evidence a run is judged
#:   on -- faulting them blinds the run rather than testing anything;
#: * the traffic driver (task 43) *is* the measurement -- faulting it changes
#:   the load instead of the system under test.
#:
#: Listed rather than merely omitted so a test can assert the exclusion is
#: intended, and so adding a support container later is a decision.
SUPPORT_CONTAINERS: Final[frozenset[str]] = frozenset(
    {
        "chaos-demo-otel-collector",
        "chaos-demo-prometheus",
        "chaos-demo-traffic",
    }
)

#: Names the platform uses for its own containers. Matching one of these is
#: refused with its own reason, ahead of the allowlist check, so the message
#: says what was actually attempted.
PLATFORM_RESERVED_PREFIXES: Final[tuple[str, ...]] = (
    "chaos-platform",
    "chaos_platform",
)


class TargetError(ValueError):
    """A target was refused. Base of every refusal here."""


class UnknownTargetError(TargetError):
    """The name is not on the demo-app allowlist."""


class PlatformTargetRefused(TargetError):
    """The name is one of the platform's own containers.

    Deliberately not an ``UnknownTargetError``: this is not a typo, it is an
    attempt to fault the system performing the fault.
    """


def _is_platform(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered.startswith(PLATFORM_RESERVED_PREFIXES)


def require_demo_container(name: str) -> str:
    """Return ``name`` if it is a demo-app container, or refuse."""
    return _require(name, DEMO_APP_CONTAINERS, "container")


def require_demo_service(name: str) -> str:
    """Return ``name`` if it is a demo-app service, or refuse."""
    return _require(name, DEMO_APP_SERVICES, "service")


def _require(name: str, allowed: frozenset[str], kind: str) -> str:
    stripped = (name or "").strip()
    if not stripped:
        raise UnknownTargetError(f"an experiment needs a target {kind}")
    if _is_platform(stripped):
        raise PlatformTargetRefused(
            f"{stripped!r} is one of the platform's own containers;"
            " the platform can never be a fault target"
        )
    if stripped not in allowed:
        raise UnknownTargetError(
            f"{stripped!r} is not a demo-app {kind};"
            f" the allowlist is {', '.join(sorted(allowed))}"
        )
    return stripped
