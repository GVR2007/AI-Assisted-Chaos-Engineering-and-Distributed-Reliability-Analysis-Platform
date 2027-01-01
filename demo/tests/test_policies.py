"""The per-hop resilience contract from design section 7, asserted literally.

These numbers are a design parameter of the demo, not a tuning knob. If one of
them changes, the demo stops producing the bounded, visible impact the
experiments are built around, so the change has to be deliberate.
"""

from __future__ import annotations

import pytest

from demo_app.policies import (
    ALL_POLICIES,
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
    POLICIES_BY_NAME,
    Delivery,
    FailureMode,
    HopPolicy,
)


def test_gateway_to_orders_is_two_seconds_one_retry_no_fallback() -> None:
    # Arrange / Act
    policy = GATEWAY_TO_ORDERS

    # Assert
    assert policy.timeout_seconds == 2.0
    assert policy.retries == 1
    assert policy.attempts == 2
    assert policy.backoff_seconds == 0.2
    assert policy.fallback is None
    assert policy.failure_mode is FailureMode.PROPAGATE
    assert policy.concurrency_limit == 50
    assert policy.delivery is Delivery.SYNCHRONOUS


def test_orders_to_postgres_is_five_seconds_no_retry_and_returns_503() -> None:
    policy = ORDERS_TO_POSTGRES

    assert policy.timeout_seconds == 5.0
    assert policy.retries == 0
    assert policy.attempts == 1
    assert policy.fallback is None
    assert policy.failure_mode is FailureMode.PROPAGATE
    assert policy.failure_status == 503


def test_orders_to_payments_is_asynchronous_and_never_errors_the_request() -> None:
    policy = ORDERS_TO_PAYMENTS

    assert policy.delivery is Delivery.ASYNCHRONOUS
    assert policy.failure_mode is FailureMode.BACKPRESSURE
    assert policy.retries == 0
    assert policy.fallback is None
    # Backpressure is the symptom, so no HTTP status is ever attached to it.
    assert policy.failure_status is None


def test_inventory_to_redis_is_500ms_falling_back_to_postgres() -> None:
    policy = INVENTORY_TO_REDIS

    assert policy.timeout_seconds == 0.5
    assert policy.retries == 0
    assert policy.failure_mode is FailureMode.FALLBACK
    assert policy.fallback == "postgres"


def test_orders_to_inventory_is_declared_separately_from_the_fixed_four() -> None:
    # Section 7 names no caller for inventory; this hop is the demo's own.
    assert ORDERS_TO_INVENTORY.failure_mode is FailureMode.PROPAGATE
    assert ORDERS_TO_INVENTORY.retries == 0
    assert ORDERS_TO_INVENTORY.failure_status == 503


def test_every_policy_is_registered_once_under_its_own_name() -> None:
    assert len(POLICIES_BY_NAME) == len(ALL_POLICIES)
    for policy in ALL_POLICIES:
        assert POLICIES_BY_NAME[policy.name] is policy


def test_policies_are_frozen_so_a_service_cannot_retune_a_hop() -> None:
    with pytest.raises(AttributeError):
        GATEWAY_TO_ORDERS.timeout_seconds = 99.0  # type: ignore[misc]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"retries": -1}, "retries cannot be negative"),
        ({"retries": 2, "backoff_seconds": None}, "needs a backoff"),
        ({"timeout_seconds": 0.0}, "timeout must be positive"),
        ({"fallback": "cache"}, "fallback mode and fallback disagree"),
    ],
)
def test_an_incoherent_policy_is_rejected_at_construction(
    kwargs: dict[str, object], message: str
) -> None:
    base = {
        "name": "test->peer",
        "timeout_seconds": 1.0,
        "retries": 0,
        "failure_mode": FailureMode.PROPAGATE,
    }

    with pytest.raises(ValueError, match=message):
        HopPolicy(**{**base, **kwargs})  # type: ignore[arg-type]


def test_a_fallback_policy_must_name_its_fallback() -> None:
    with pytest.raises(ValueError, match="fallback mode and fallback disagree"):
        HopPolicy(
            name="test->cache",
            timeout_seconds=1.0,
            retries=0,
            failure_mode=FailureMode.FALLBACK,
        )
