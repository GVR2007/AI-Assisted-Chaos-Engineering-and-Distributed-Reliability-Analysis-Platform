"""Per-hop resilience configuration for the demo application.

Section 7 of ``docs/superpowers/specs/2026-12-31-chaos-platform-design.md``
fixes the propagation behaviour of four hops. Those numbers are a design
parameter of the demo, not a tuning knob: one injected fault has to cause
visible but bounded impact. They are declared here once so the code and the
tests read the same source.

How much of a policy is actually read at runtime differs by field, and saying
otherwise would overstate it:

- ``timeout_seconds``, ``retries``, ``backoff_seconds`` and
  ``concurrency_limit`` drive :func:`demo_app.execute.call_with_policy`, so a
  change here changes behaviour.
- ``failure_status`` is read when a hop's error becomes a response.
- ``fallback``, ``failure_mode`` and ``delivery`` are documentation the
  invariants in ``__post_init__`` check for consistency. The inventory
  fallback is implemented in ``services/inventory.py``, which does not
  consult ``fallback`` to decide to use Postgres.

Three hops the demo needs are not in section 7 and are declared here as
separate policies, so none of the fixed four is bent to cover them:

- ``orders -> inventory``: section 7 names no caller for ``inventory``, and the
  demo needs it on the synchronous request path so a single request traverses
  three services.
- ``inventory -> postgres`` and ``payments -> postgres``: the fallback read and
  the consumer's write follow the same contract section 7 fixes for
  ``orders -> postgres`` — 5s, no retry, no fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Delivery(StrEnum):
    """How a hop reaches its peer."""

    SYNCHRONOUS = "synchronous"
    ASYNCHRONOUS = "asynchronous"


class FailureMode(StrEnum):
    """What the caller sees when the hop fails."""

    PROPAGATE = "propagate"
    """The error reaches the caller. Impact is visible."""

    FALLBACK = "fallback"
    """A secondary source answers instead. The user path degrades, not breaks."""

    BACKPRESSURE = "backpressure"
    """Nothing surfaces on the request. Failure shows as consumer lag."""


@dataclass(frozen=True, slots=True)
class HopPolicy:
    """The fixed resilience contract for one dependency hop."""

    name: str
    timeout_seconds: float
    retries: int
    failure_mode: FailureMode
    backoff_seconds: float | None = None
    fallback: str | None = None
    concurrency_limit: int | None = None
    delivery: Delivery = Delivery.SYNCHRONOUS
    failure_status: int | None = None

    @property
    def attempts(self) -> int:
        """Total calls made, the first try included."""
        return self.retries + 1

    def __post_init__(self) -> None:
        if self.retries < 0:
            raise ValueError(f"{self.name}: retries cannot be negative")
        if self.retries and self.backoff_seconds is None:
            raise ValueError(f"{self.name}: a retrying hop needs a backoff")
        if self.timeout_seconds <= 0:
            raise ValueError(f"{self.name}: timeout must be positive")
        if (self.failure_mode is FailureMode.FALLBACK) != bool(self.fallback):
            raise ValueError(f"{self.name}: fallback mode and fallback disagree")


GATEWAY_TO_ORDERS = HopPolicy(
    name="gateway->orders",
    timeout_seconds=2.0,
    retries=1,
    backoff_seconds=0.2,
    failure_mode=FailureMode.PROPAGATE,
    fallback=None,
    # Bounded queueing: the gateway sheds load instead of growing a queue.
    concurrency_limit=50,
    # Chosen here, not in section 7: the section says errors surface, not with
    # which code. A timeout is what this hop's failure is, so 504.
    failure_status=504,
)

ORDERS_TO_POSTGRES = HopPolicy(
    name="orders->postgres",
    timeout_seconds=5.0,
    retries=0,
    failure_mode=FailureMode.PROPAGATE,
    fallback=None,
    failure_status=503,
)

ORDERS_TO_PAYMENTS = HopPolicy(
    name="orders->payments",
    # Chosen here, not in section 7: the section fixes only that this hop is
    # asynchronous. The publish still needs a bound, or a slow broker stalls
    # the request this hop exists not to touch. A failed publish is never an
    # error the caller sees.
    timeout_seconds=1.0,
    retries=0,
    failure_mode=FailureMode.BACKPRESSURE,
    fallback=None,
    delivery=Delivery.ASYNCHRONOUS,
)

INVENTORY_TO_REDIS = HopPolicy(
    name="inventory->redis",
    timeout_seconds=0.5,
    retries=0,
    failure_mode=FailureMode.FALLBACK,
    fallback="postgres",
)

ORDERS_TO_INVENTORY = HopPolicy(
    name="orders->inventory",
    timeout_seconds=1.0,
    retries=0,
    failure_mode=FailureMode.PROPAGATE,
    fallback=None,
    failure_status=503,
)

INVENTORY_TO_POSTGRES = HopPolicy(
    name="inventory->postgres",
    timeout_seconds=5.0,
    retries=0,
    failure_mode=FailureMode.PROPAGATE,
    fallback=None,
    failure_status=503,
)

PAYMENTS_TO_POSTGRES = HopPolicy(
    name="payments->postgres",
    timeout_seconds=5.0,
    retries=0,
    failure_mode=FailureMode.PROPAGATE,
    fallback=None,
    failure_status=503,
)

ALL_POLICIES: tuple[HopPolicy, ...] = (
    GATEWAY_TO_ORDERS,
    ORDERS_TO_POSTGRES,
    ORDERS_TO_PAYMENTS,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    INVENTORY_TO_POSTGRES,
    PAYMENTS_TO_POSTGRES,
)

POLICIES_BY_NAME: dict[str, HopPolicy] = {policy.name: policy for policy in ALL_POLICIES}
