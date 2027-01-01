"""Issue #12: a refused publish must not lose the payment.

The refusal itself was surfaced -- `payment_queued: false`, two warnings, a
demo_hop_failures count -- so it was never swallowed. What was missing is
anything that recovers it: no outbox, no retry, no reconciliation, and the
order row recorded nothing about its payment never having been queued.
Nothing reached the stream, so there was no lag and no pending entry either,
while design section 7 says this hop's failure "shows as consumer lag and
backpressure". Dropping the message produces neither.

One nuance the reviewer kept, and this preserves: with the cache *paused*,
xadd times out but the message **is** in the stream once it is unpaused. So
a timeout means "unknown", not "not queued", and must not be reported as a
definite loss.
"""

from __future__ import annotations

import asyncio

import httpx

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository
from demo_app.clients.redis_stream import (
    PaymentRequest,
    PaymentsPublisher,
    PublishOutcome,
    republish_unsettled,
)
from demo_app.errors import DependencyTimeout, DependencyUnavailable
from demo_app.policies import ORDERS_TO_INVENTORY, ORDERS_TO_PAYMENTS, ORDERS_TO_POSTGRES
from demo_app.services import orders
from fakes import FakePool, FakeRedis

ORDER = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
STOCK_OK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}
REQUEST = PaymentRequest(order_id="order-1", amount_cents=1999)


def _publisher(redis: FakeRedis) -> PaymentsPublisher:
    return PaymentsPublisher(redis, ORDERS_TO_PAYMENTS)


# --------------------------------------------------------------------------
# A refusal and a timeout are different facts.
# --------------------------------------------------------------------------


async def test_a_successful_publish_reports_queued() -> None:
    # Act
    result = await _publisher(FakeRedis()).publish(REQUEST)

    # Assert
    assert result.outcome is PublishOutcome.QUEUED
    assert result.message_id is not None


async def test_a_refused_publish_reports_unqueued() -> None:
    """The cache is stopped: nothing was ever delivered."""
    # Act
    result = await _publisher(FakeRedis(error=OSError("connection refused"))).publish(
        REQUEST
    )

    # Assert
    assert result.outcome is PublishOutcome.REFUSED
    assert result.message_id is None


async def test_a_timed_out_publish_reports_unknown_not_unqueued() -> None:
    """The cache is paused: the message may well be in the stream already.

    Reporting this as a definite loss is what would make a republish
    duplicate a payment that had in fact landed.
    """

    # Arrange: a publish that exceeds the hop's 1s timeout.
    class SlowRedis(FakeRedis):
        async def xadd(self, *args: object, **kwargs: object) -> object:
            raise DependencyTimeout("orders->payments", "timed out")

    # Act
    result = await _publisher(SlowRedis()).publish(REQUEST)

    # Assert
    assert result.outcome is PublishOutcome.UNKNOWN


# --------------------------------------------------------------------------
# The order row records what happened to its payment.
# --------------------------------------------------------------------------


def _orders_app(pool: FakePool, redis: FakeRedis):
    deps = orders.OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, json=STOCK_OK)
                ),
                base_url="http://inventory.test",
            ),
        ),
        repository=OrderRepository(pool, ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
    )
    return orders.create_app(deps)


async def test_a_queued_payment_is_recorded_on_the_order(client_factory) -> None:
    # Arrange
    pool = FakePool()

    # Act
    response = await client_factory(_orders_app(pool, FakeRedis())).post(
        "/orders", json=ORDER
    )

    # Assert
    assert response.json()["payment_queued"] is True
    statuses = [
        args for method, query, args in pool.calls if "payment_status" in query
    ]
    assert statuses, [query for _m, query, _a in pool.calls]
    assert PublishOutcome.QUEUED in statuses[-1]


async def test_an_unqueued_payment_is_recorded_on_the_order(client_factory) -> None:
    """The finding: the row said nothing, so nothing could find it again."""
    # Arrange
    pool = FakePool()
    redis = FakeRedis(error=OSError("connection refused"))

    # Act
    response = await client_factory(_orders_app(pool, redis)).post(
        "/orders", json=ORDER
    )

    # Assert: the checkout still succeeds -- backpressure, not an error.
    assert response.status_code == 201
    assert response.json()["payment_queued"] is False
    statuses = [
        args for method, query, args in pool.calls if "payment_status" in query
    ]
    assert PublishOutcome.REFUSED in statuses[-1]


# --------------------------------------------------------------------------
# The outbox: unsettled payments are published again.
# --------------------------------------------------------------------------


async def test_an_unqueued_payment_is_republished() -> None:
    """Recovery, which is the part that did not exist at all."""
    # Arrange: one order whose payment never reached the stream.
    pool = FakePool(rows=[{"order_id": "order-1", "amount_cents": 1999}])
    repository = OrderRepository(pool, ORDERS_TO_POSTGRES)
    redis = FakeRedis()

    # Act
    republished = await republish_unsettled(repository, _publisher(redis))

    # Assert: it is on the stream and the row is marked queued.
    assert republished == 1
    assert len(redis.stream) == 1
    assert redis.stream[0][1]["order_id"] == "order-1"


async def test_republishing_does_nothing_when_every_payment_is_settled() -> None:
    # Arrange
    repository = OrderRepository(FakePool(rows=[]), ORDERS_TO_POSTGRES)
    redis = FakeRedis()

    # Act / Assert
    assert await republish_unsettled(repository, _publisher(redis)) == 0
    assert redis.stream == []


async def test_a_republish_that_fails_again_leaves_the_row_unsettled() -> None:
    """So the next sweep picks it up rather than marking it done."""
    # Arrange
    pool = FakePool(rows=[{"order_id": "order-1", "amount_cents": 1999}])
    repository = OrderRepository(pool, ORDERS_TO_POSTGRES)
    redis = FakeRedis(error=OSError("still refused"))

    # Act
    republished = await republish_unsettled(repository, _publisher(redis))

    # Assert
    assert republished == 0
    assert redis.stream == []


async def test_a_republish_is_safe_to_repeat() -> None:
    """The payments table dedupes on order_id, so a double send cannot
    double-charge -- which is what makes republishing an unknown safe."""
    # Arrange
    pool = FakePool(rows=[{"order_id": "order-1", "amount_cents": 1999}])
    repository = OrderRepository(pool, ORDERS_TO_POSTGRES)
    redis = FakeRedis()

    # Act
    await republish_unsettled(repository, _publisher(redis))
    pool.rows = [{"order_id": "order-1", "amount_cents": 1999}]
    await republish_unsettled(repository, _publisher(redis))

    # Assert: two messages, one payment -- the consumer's ON CONFLICT handles it.
    assert len(redis.stream) == 2
    assert {fields["order_id"] for _id, fields in redis.stream} == {"order-1"}


async def test_the_orders_service_sweeps_its_outbox_in_the_background() -> None:
    """The sweep has to run on its own, or nothing recovers a lost payment."""
    # Arrange: one order whose payment never reached the broker.
    pool = FakePool(rows=[{"order_id": "order-1", "amount_cents": 1999}])
    redis = FakeRedis()
    app = _orders_app(pool, redis)

    # Act: entering the lifespan starts the sweep.
    async with app.router.lifespan_context(app):
        for _ in range(20):
            if redis.stream:
                break
            await asyncio.sleep(0)

    # Assert
    assert len(redis.stream) == 1
    assert redis.stream[0][1]["order_id"] == "order-1"


async def test_the_sweep_survives_a_broker_that_is_still_down() -> None:
    # Arrange
    pool = FakePool(rows=[{"order_id": "order-1", "amount_cents": 1999}])
    app = _orders_app(pool, FakeRedis(error=OSError("still down")))

    # Act / Assert: the lifespan completes rather than raising.
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)


async def test_the_sweep_survives_a_database_that_is_down() -> None:
    """Both of its dependencies can be faulted at once."""
    # Arrange
    app = _orders_app(FakePool(error=OSError("postgres down")), FakeRedis())

    # Act / Assert
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)


async def test_a_failure_to_record_the_status_does_not_fail_the_order(
    client_factory, caplog
) -> None:
    """The order is written and the response is owed; the sweep catches up.

    A pool that answers the insert and then refuses the status update is the
    narrow window between the two writes.
    """
    # Arrange
    import logging

    caplog.set_level(logging.INFO)

    class InsertThenRefuse(FakePool):
        async def execute(self, query: str, *args: object) -> object:
            self.calls.append(("execute", query, args))
            raise OSError("postgres went away")

    # Act
    response = await client_factory(
        _orders_app(InsertThenRefuse(), FakeRedis())
    ).post("/orders", json=ORDER)

    # Assert: still a 201, and the failure is stated rather than swallowed.
    assert response.status_code == 201
    assert any(record.levelno >= logging.ERROR for record in caplog.records)
    assert "payment status" in caplog.text


async def test_an_insert_that_returns_no_row_is_a_dependency_failure(
    client_factory,
) -> None:
    """RETURNING always yields a row; nothing back means the write did not
    happen, which must be a 503 rather than an order with no fields."""

    # Arrange
    class SilentPool(FakePool):
        async def fetchrow(self, query: str, *args: object) -> object:
            self.calls.append(("fetchrow", query, args))
            return None

    # Act
    response = await client_factory(_orders_app(SilentPool(), FakeRedis())).post(
        "/orders", json=ORDER
    )

    # Assert
    assert response.status_code == 503


async def test_the_sweep_logs_a_failure_and_keeps_running(caplog) -> None:
    # Arrange
    import logging

    from demo_app.services.orders import sweep_outbox_forever

    caplog.set_level(logging.INFO)
    deps = orders.OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, json=STOCK_OK)
                ),
                base_url="http://inventory.test",
            ),
        ),
        repository=OrderRepository(
            FakePool(error=OSError("postgres down")), ORDERS_TO_POSTGRES
        ),
        payments=PaymentsPublisher(FakeRedis(), ORDERS_TO_PAYMENTS),
    )

    # Act
    task = asyncio.create_task(sweep_outbox_forever(deps, interval_seconds=0))
    for _ in range(50):
        if "outbox sweep failed" in caplog.text:
            break
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert
    assert "outbox sweep failed" in caplog.text
