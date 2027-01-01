"""The Postgres repositories and the hop policy they run every statement under."""

from __future__ import annotations

import pytest

from demo_app.clients.postgres import (
    OrderRepository,
    PaymentRepository,
    PostgresGateway,
    StockRepository,
)
from demo_app.errors import DependencyTimeout, DependencyUnavailable
from demo_app.policies import ORDERS_TO_POSTGRES, PAYMENTS_TO_POSTGRES
from fakes import FakePool


async def test_inserting_an_order_sends_the_trace_id_with_the_row() -> None:
    # Arrange
    pool = FakePool()
    repository = OrderRepository(pool, ORDERS_TO_POSTGRES)

    # Act
    await repository.insert_order("abc", "demo-widget", 2, 1999, "f" * 32)

    # Assert
    method, query, args = pool.calls[0]
    # fetchrow, not execute: the insert RETURNs the stored row so a replayed
    # request can be answered with the order the first attempt wrote (#6).
    assert method == "fetchrow"
    assert "INSERT INTO orders" in query
    assert "ON CONFLICT (idempotency_key)" in query
    # The row starts at `pending`: the publish has not been tried yet, so a
    # crash before it leaves a row the outbox sweep recovers (issue #12).
    # With no key supplied the order id is used, so the row is still unique.
    assert args == ("abc", "demo-widget", 2, 1999, "f" * 32, "pending", "abc")


async def test_fetching_a_missing_order_returns_none() -> None:
    repository = OrderRepository(FakePool(row=None), ORDERS_TO_POSTGRES)

    assert await repository.fetch_order("abc") is None


async def test_reading_stock_coerces_the_quantity() -> None:
    repository = StockRepository(FakePool(value="17"), ORDERS_TO_POSTGRES)

    assert await repository.read_quantity("demo-widget") == 17


async def test_reading_an_absent_sku_returns_none() -> None:
    repository = StockRepository(FakePool(value=None), ORDERS_TO_POSTGRES)

    assert await repository.read_quantity("nope") is None


async def test_recording_a_payment_is_idempotent_by_order_id() -> None:
    pool = FakePool()
    repository = PaymentRepository(pool, PAYMENTS_TO_POSTGRES)

    await repository.record_payment("order-1", 1999, "settled", "a" * 32)

    _method, query, _args = pool.calls[0]
    assert "ON CONFLICT (order_id) DO NOTHING" in query


async def test_fetching_a_payment_returns_a_plain_dict() -> None:
    row = {"order_id": "order-1", "amount_cents": 1, "status": "settled", "trace_id": ""}
    repository = PaymentRepository(FakePool(row=row), PAYMENTS_TO_POSTGRES)

    assert await repository.fetch_payment("order-1") == row


async def test_fetching_an_absent_payment_returns_none() -> None:
    repository = PaymentRepository(FakePool(row=None), PAYMENTS_TO_POSTGRES)

    assert await repository.fetch_payment("nope") is None


async def test_a_driver_error_becomes_a_dependency_failure() -> None:
    gateway = PostgresGateway(FakePool(error=OSError("refused")), ORDERS_TO_POSTGRES)

    with pytest.raises(DependencyUnavailable, match="orders->postgres"):
        await gateway.run(lambda pool: pool.execute("SELECT 1"))


async def test_a_slow_statement_hits_the_five_second_timeout() -> None:
    # Arrange: assert the bound the policy declares, without waiting five seconds.
    slow = FakePool(delay=0.2)
    policy = ORDERS_TO_POSTGRES.__class__(
        name=ORDERS_TO_POSTGRES.name,
        timeout_seconds=0.05,
        retries=ORDERS_TO_POSTGRES.retries,
        failure_mode=ORDERS_TO_POSTGRES.failure_mode,
        failure_status=ORDERS_TO_POSTGRES.failure_status,
    )
    gateway = PostgresGateway(slow, policy)

    # Act / Assert
    with pytest.raises(DependencyTimeout):
        await gateway.run(lambda pool: pool.execute("SELECT 1"))


def test_the_gateway_exposes_the_policy_it_enforces() -> None:
    gateway = PostgresGateway(FakePool(), ORDERS_TO_POSTGRES)

    assert gateway.policy is ORDERS_TO_POSTGRES
    assert gateway.policy.timeout_seconds == 5.0
    assert gateway.policy.retries == 0
