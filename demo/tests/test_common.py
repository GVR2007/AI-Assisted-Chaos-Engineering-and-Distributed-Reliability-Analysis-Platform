"""Translating a dependency failure into the status its policy specifies."""

from __future__ import annotations

from demo_app.errors import (
    DependencyTimeout,
    DependencyUnavailable,
    Overloaded,
    UpstreamRejected,
)
from demo_app.policies import GATEWAY_TO_ORDERS, ORDERS_TO_POSTGRES
from demo_app.services.common import as_http_error, as_rejection


def test_a_postgres_failure_uses_the_503_its_policy_names() -> None:
    error = as_http_error(
        DependencyUnavailable("orders->postgres", "down"), ORDERS_TO_POSTGRES
    )

    assert error.status_code == 503


def test_a_postgres_timeout_also_uses_the_503_its_policy_names() -> None:
    # A policy with an explicit status wins over the generic timeout mapping.
    error = as_http_error(
        DependencyTimeout("orders->postgres", "slow"), ORDERS_TO_POSTGRES
    )

    assert error.status_code == 503


def test_a_timeout_on_a_hop_without_a_declared_status_is_a_504() -> None:
    policy = ORDERS_TO_POSTGRES.__class__(
        name="test->peer",
        timeout_seconds=1.0,
        retries=0,
        failure_mode=ORDERS_TO_POSTGRES.failure_mode,
    )

    error = as_http_error(DependencyTimeout("test->peer", "slow"), policy)

    assert error.status_code == 504


def test_an_outage_on_a_hop_without_a_declared_status_is_a_503() -> None:
    policy = ORDERS_TO_POSTGRES.__class__(
        name="test->peer",
        timeout_seconds=1.0,
        retries=0,
        failure_mode=ORDERS_TO_POSTGRES.failure_mode,
    )

    error = as_http_error(DependencyUnavailable("test->peer", "down"), policy)

    assert error.status_code == 503


def test_shedding_is_reported_as_429_not_as_an_outage() -> None:
    # Arrange / Act
    error = as_http_error(
        Overloaded("gateway->orders", "concurrency limit of 50 full"),
        GATEWAY_TO_ORDERS,
    )

    # Assert: the dependency is fine; this hop's own limit refused the call.
    assert error.status_code == 429
    assert "concurrency limit" in error.detail


def test_a_peer_refusal_keeps_its_own_status() -> None:
    error = as_rejection(UpstreamRejected("orders->inventory", 404, "unknown sku"))

    assert error.status_code == 404
    assert error.detail == "unknown sku"
