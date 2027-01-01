"""Issue #11: a cache restart must not leave payments permanently broken.

The consumer group was created once at startup and the cache runs with no
persistence, so a restart removed the group. Reproduced: after emptying the
keyspace the group-missing error repeated indefinitely, a new publish still
returned a message id -- so checkouts reported `payment_queued: true` -- and
nothing was ever recorded. Health stayed ok and the task stayed alive, so
nothing surfaced; no payment settled until payments was restarted by hand.

Separately, group creation was awaited unguarded in the lifespan, so if the
cache was down when payments started, startup failed and even /healthz was
unavailable -- contradicting wiring.py's claim that a service starts even
when its dependencies are faulted.
"""

from __future__ import annotations

import asyncio
import logging

from demo_app.clients.postgres import PaymentRepository
from demo_app.clients.redis_stream import PaymentRequest, PaymentsConsumer
from demo_app.policies import PAYMENTS_TO_POSTGRES
from demo_app.services.payments import PaymentsDeps, create_app
from fakes import FakePool, FakeRedis

MESSAGE = {"order_id": "order-1", "amount_cents": "1999"}


class Recorder:
    def __init__(self) -> None:
        self.recorded: list[str] = []

    async def __call__(self, request: PaymentRequest, trace_id: str) -> None:
        self.recorded.append(request.order_id)


async def test_a_missing_group_is_recreated_rather_than_failing_for_ever() -> None:
    """The finding: the error repeated indefinitely and nothing recreated it."""
    # Arrange: the cache restarted, so the group is gone.
    redis = FakeRedis(group_exists=False)
    consumer = PaymentsConsumer(redis, Recorder())

    # Act
    processed = await consumer.poll_once(block_ms=1)

    # Assert: the poll recovered instead of raising, and the group is back.
    assert processed == 0
    assert redis.groups == [("demo.payments.requests", "payments-workers")]
    assert redis.group_exists is True


async def test_payments_settle_again_after_the_group_is_recreated() -> None:
    """Recovery has to restore settlement, not just stop the error."""
    # Arrange
    redis = FakeRedis(group_exists=False)
    recorder = Recorder()
    consumer = PaymentsConsumer(redis, recorder)

    # Act: the first poll recreates the group; a message then arrives.
    await consumer.poll_once(block_ms=1)
    redis.stream.append(("1-0", dict(MESSAGE)))
    processed = await consumer.poll_once(block_ms=1)

    # Assert
    assert processed == 1
    assert recorder.recorded == ["order-1"]


async def test_a_missing_group_is_logged_as_an_error(caplog) -> None:
    """It was silent, so a demo looked healthy while nothing settled."""
    # Arrange
    caplog.set_level(logging.INFO)
    redis = FakeRedis(group_exists=False)

    # Act
    await PaymentsConsumer(redis, Recorder()).poll_once(block_ms=1)

    # Assert
    assert any(
        record.levelno >= logging.ERROR for record in caplog.records
    ), caplog.text
    assert "group" in caplog.text.lower()


async def test_a_real_broker_failure_is_still_raised() -> None:
    """Only the group-missing case recovers; the rest must still surface."""
    # Arrange
    redis = FakeRedis(error=ConnectionError("redis down"))
    consumer = PaymentsConsumer(redis, Recorder())

    # Act / Assert
    try:
        await consumer.poll_once(block_ms=1)
    except ConnectionError:
        return
    raise AssertionError("a connection failure must not be swallowed")


async def test_the_service_still_starts_when_the_cache_is_down() -> None:
    """wiring.py promises a service starts even when its deps are faulted."""
    # Arrange: every call to the cache fails, group creation included.
    redis = FakeRedis(group_error=ConnectionError("redis down"))
    app = create_app(
        PaymentsDeps(
            consumer=PaymentsConsumer(redis, Recorder()),
            repository=PaymentRepository(FakePool(), PAYMENTS_TO_POSTGRES),
        )
    )

    # Act / Assert: the lifespan completes rather than raising.
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)


async def test_a_failed_startup_is_logged_rather_than_swallowed(caplog) -> None:
    # Arrange
    caplog.set_level(logging.INFO)
    redis = FakeRedis(group_error=ConnectionError("redis down"))
    app = create_app(
        PaymentsDeps(
            consumer=PaymentsConsumer(redis, Recorder()),
            repository=PaymentRepository(FakePool(), PAYMENTS_TO_POSTGRES),
        )
    )

    # Act
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)

    # Assert: degraded startup is visible, not silent.
    assert any(record.levelno >= logging.ERROR for record in caplog.records)


async def test_healthz_answers_even_though_the_cache_is_down(client_factory) -> None:
    """The finding's second half: /healthz was unavailable entirely."""
    # Arrange
    redis = FakeRedis(group_error=ConnectionError("redis down"))
    app = create_app(
        PaymentsDeps(
            consumer=PaymentsConsumer(redis, Recorder()),
            repository=PaymentRepository(FakePool(), PAYMENTS_TO_POSTGRES),
        ),
        run_consumer=False,
    )

    # Act
    response = await client_factory(app).get("/healthz")

    # Assert
    assert response.status_code == 200


class AlwaysFailingConsumer:
    """A consumer whose broker never answers."""

    def __init__(self) -> None:
        self.polls = 0

    async def poll_once(self) -> int:
        self.polls += 1
        await asyncio.sleep(0)
        raise ConnectionError("redis down")

    async def reclaim_pending(self) -> int:
        return 0

    async def pending_count(self) -> int:
        return 0


async def test_a_sustained_outage_is_escalated_from_warning_to_error(
    caplog, monkeypatch
) -> None:
    """A run of failures must not stay buried among warnings."""
    # Arrange: no backoff, so the run happens within the test.
    from demo_app.services import payments as payments_module

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(payments_module, "POLL_ERROR_BACKOFF_SECONDS", 0)
    consumer = AlwaysFailingConsumer()

    # Act
    task = asyncio.create_task(
        payments_module.consume_forever(consumer)  # type: ignore[arg-type]
    )
    while consumer.polls < payments_module.CONSECUTIVE_FAILURES_BEFORE_ERROR:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors, caplog.text
    assert "in a row" in errors[0].getMessage()


async def test_one_failure_alone_stays_a_warning(caplog, monkeypatch) -> None:
    """The control: escalation must mean something."""
    # Arrange
    from demo_app.services import payments as payments_module

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(payments_module, "POLL_ERROR_BACKOFF_SECONDS", 0)

    class OnceFailingConsumer(AlwaysFailingConsumer):
        async def poll_once(self) -> int:
            self.polls += 1
            await asyncio.sleep(0)
            if self.polls == 1:
                raise ConnectionError("redis blipped")
            return 0

    consumer = OnceFailingConsumer()

    # Act
    task = asyncio.create_task(
        payments_module.consume_forever(consumer)  # type: ignore[arg-type]
    )
    while consumer.polls < 3:
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert: warned, never escalated, and the recovery is stated.
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "recovered" in caplog.text
