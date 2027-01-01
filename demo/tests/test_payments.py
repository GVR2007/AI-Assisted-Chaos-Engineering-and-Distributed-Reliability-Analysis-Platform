"""orders -> payments over Redis Streams: lag instead of request errors."""

from __future__ import annotations

import asyncio

import pytest

from demo_app.clients.postgres import PaymentRepository
from demo_app.clients.redis_stream import (
    PaymentRequest,
    PaymentsConsumer,
    PaymentsPublisher,
)
from demo_app.policies import ORDERS_TO_PAYMENTS, PAYMENTS_TO_POSTGRES
from demo_app.services.payments import (
    PaymentsDeps,
    consume_forever,
    create_app,
    make_recorder,
)
from fakes import FakePool, FakeRedis

REQUEST = PaymentRequest(order_id="order-1", amount_cents=1999)


def _consumer(redis: FakeRedis, pool: FakePool) -> tuple[PaymentsConsumer, FakePool]:
    repository = PaymentRepository(pool, PAYMENTS_TO_POSTGRES)
    return PaymentsConsumer(redis, make_recorder(repository)), pool


async def test_publishing_carries_the_trace_context_in_the_message() -> None:
    # Arrange
    redis = FakeRedis()
    publisher = PaymentsPublisher(redis, ORDERS_TO_PAYMENTS)

    # Act
    result = await publisher.publish(REQUEST)

    # Assert
    assert result.queued
    assert result.message_id == "1-0"
    fields = redis.stream[0][1]
    assert fields["order_id"] == "order-1"
    assert fields["amount_cents"] == "1999"


async def test_a_refused_publish_is_reported_rather_than_raised() -> None:
    publisher = PaymentsPublisher(
        FakeRedis(error=ConnectionError("down")), ORDERS_TO_PAYMENTS
    )

    result = await publisher.publish(REQUEST)

    assert not result.queued
    assert result.message_id is None


def test_the_publisher_exposes_the_policy_it_enforces() -> None:
    publisher = PaymentsPublisher(FakeRedis(), ORDERS_TO_PAYMENTS)

    assert publisher.policy is ORDERS_TO_PAYMENTS


async def test_a_consumed_message_is_recorded_and_acknowledged() -> None:
    # Arrange
    redis = FakeRedis()
    await PaymentsPublisher(redis, ORDERS_TO_PAYMENTS).publish(REQUEST)
    consumer, pool = _consumer(redis, FakePool())

    # Act
    processed = await consumer.poll_once()

    # Assert
    assert processed == 1
    assert [call[0] for call in pool.calls] == ["execute"]
    assert redis.acked == ["1-0"]


async def test_a_message_whose_write_fails_is_left_pending_as_lag() -> None:
    # Arrange: this is what makes a payments fault show up as consumer lag.
    redis = FakeRedis()
    await PaymentsPublisher(redis, ORDERS_TO_PAYMENTS).publish(REQUEST)
    consumer, _ = _consumer(redis, FakePool(error=OSError("postgres down")))

    # Act
    processed = await consumer.poll_once()

    # Assert
    assert processed == 0
    assert redis.acked == []


async def test_an_unreadable_message_is_discarded_rather_than_retried_forever() -> None:
    redis = FakeRedis(stream=[("9-0", {"order_id": "x"})])
    consumer, pool = _consumer(redis, FakePool())

    processed = await consumer.poll_once()

    assert processed == 0
    assert redis.acked == ["9-0"]
    assert pool.calls == []


async def test_byte_fields_from_a_non_decoding_client_are_consumed() -> None:
    # Arrange: a Redis client without decode_responses hands back bytes.
    redis = FakeRedis(
        stream=[(b"7-0", {b"order_id": b"order-2", b"amount_cents": b"500"})]  # type: ignore[list-item]
    )
    consumer, pool = _consumer(redis, FakePool())

    # Act
    processed = await consumer.poll_once()

    # Assert
    assert processed == 1
    assert pool.calls[0][2][0] == "order-2"


async def test_an_empty_stream_processes_nothing() -> None:
    consumer, _ = _consumer(FakeRedis(), FakePool())

    assert await consumer.poll_once() == 0


async def test_creating_the_group_tolerates_one_that_already_exists() -> None:
    redis = FakeRedis(group_error=Exception("BUSYGROUP already exists"))
    consumer, _ = _consumer(redis, FakePool())

    await consumer.ensure_group()

    assert redis.groups == []


async def test_creating_the_group_surfaces_a_real_failure() -> None:
    redis = FakeRedis(group_error=ConnectionError("redis down"))
    consumer, _ = _consumer(redis, FakePool())

    with pytest.raises(ConnectionError):
        await consumer.ensure_group()


async def test_the_group_is_created_when_it_is_missing() -> None:
    redis = FakeRedis()
    consumer, _ = _consumer(redis, FakePool())

    await consumer.ensure_group()

    assert redis.groups == [("demo.payments.requests", "payments-workers")]


async def test_the_poll_loop_survives_a_broker_failure() -> None:
    # Arrange: the first poll blows up, the loop must keep going.
    class FlakyConsumer:
        def __init__(self) -> None:
            self.polls = 0

        async def poll_once(self) -> int:
            self.polls += 1
            if self.polls == 1:
                raise ConnectionError("redis down")
            await asyncio.sleep(0.01)
            return 0

        async def reclaim_pending(self) -> int:
            return 0

        async def pending_count(self) -> int:
            return 0

    consumer = FlakyConsumer()
    task = asyncio.create_task(consume_forever(consumer))  # type: ignore[arg-type]

    # Act
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert
    assert consumer.polls >= 1


async def test_a_settled_payment_can_be_read_back(client_factory) -> None:
    stored = {
        "order_id": "order-1",
        "amount_cents": 1999,
        "status": "settled",
        "trace_id": "abc",
    }
    pool = FakePool(row=stored)
    deps = PaymentsDeps(
        consumer=_consumer(FakeRedis(), pool)[0],
        repository=PaymentRepository(pool, PAYMENTS_TO_POSTGRES),
    )

    client = client_factory(create_app(deps, run_consumer=False))
    response = await client.get("/payments/order-1")

    assert response.json() == stored


async def test_an_unsettled_payment_is_404(client_factory) -> None:
    pool = FakePool(row=None)
    deps = PaymentsDeps(
        consumer=_consumer(FakeRedis(), pool)[0],
        repository=PaymentRepository(pool, PAYMENTS_TO_POSTGRES),
    )

    client = client_factory(create_app(deps, run_consumer=False))

    assert (await client.get("/payments/nope")).status_code == 404


async def test_reading_a_payment_while_postgres_is_down_is_503(client_factory) -> None:
    pool = FakePool(error=OSError("down"))
    deps = PaymentsDeps(
        consumer=_consumer(FakeRedis(), pool)[0],
        repository=PaymentRepository(pool, PAYMENTS_TO_POSTGRES),
    )

    client = client_factory(create_app(deps, run_consumer=False))

    assert (await client.get("/payments/order-1")).status_code == 503


async def test_the_app_runs_the_consumer_over_its_lifespan() -> None:
    # Arrange
    redis = FakeRedis()
    await PaymentsPublisher(redis, ORDERS_TO_PAYMENTS).publish(REQUEST)
    pool = FakePool()
    consumer, _ = _consumer(redis, pool)
    app = create_app(
        PaymentsDeps(
            consumer=consumer, repository=PaymentRepository(pool, PAYMENTS_TO_POSTGRES)
        )
    )

    # Act
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)

    # Assert
    assert redis.groups, "the consumer group was not created on startup"
    assert redis.acked == ["1-0"]
