"""Issue #10: a payment left pending by a fault must be redelivered.

Reproduced on the unfixed consumer: one write failed, the database then
"recovered", and three further polls reported `recorded=[] pending=1 lag=0`.
The consumer read only new entries (`">"`) and nothing in src reclaimed the
Pending Entries List, so a message that failed once stayed pending for good.
The order had been accepted with `payment_queued: true` and never settled,
while consumer lag -- the symptom design section 7 names -- read zero.
"""

from __future__ import annotations

import asyncio
from typing import Any

from demo_app.clients.postgres import PaymentRepository
from demo_app.clients.redis_stream import PaymentRequest, PaymentsConsumer
from demo_app.errors import DependencyUnavailable
from demo_app.policies import PAYMENTS_TO_POSTGRES
from demo_app.services.payments import PaymentsDeps, consume_forever, create_app
from fakes import FakePool, FakeRedis

MESSAGE = {"order_id": "order-1", "amount_cents": "1999"}


class Recorder:
    """A payments writer that fails a set number of times, then recovers."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls = 0
        self.recorded: list[str] = []

    async def __call__(self, request: PaymentRequest, trace_id: str) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise DependencyUnavailable("payments->postgres", "database is down")
        self.recorded.append(request.order_id)


def _consumer(redis: FakeRedis, recorder: Any) -> PaymentsConsumer:
    return PaymentsConsumer(redis, recorder)


async def test_a_message_that_failed_once_is_redelivered_after_recovery() -> None:
    """The finding, start to finish."""
    # Arrange: one message, one failing write, then a healthy database.
    redis = FakeRedis(stream=[("1-0", dict(MESSAGE))])
    recorder = Recorder(failures=1)
    consumer = _consumer(redis, recorder)

    # Act: the first poll fails and leaves the message pending.
    assert await consumer.poll_once(block_ms=1) == 0
    assert redis.acked == []
    assert await consumer.pending_count() == 1

    # The database recovers. New-message polls find nothing to do.
    assert await consumer.poll_once(block_ms=1) == 0

    # Act: reclaiming the pending list is what picks it back up.
    processed = await consumer.reclaim_pending(min_idle_ms=0)

    # Assert: settled, acknowledged, and no longer pending.
    assert processed == 1
    assert recorder.recorded == ["order-1"]
    assert redis.acked == ["1-0"]
    assert await consumer.pending_count() == 0


async def test_reclaiming_an_empty_pending_list_does_nothing() -> None:
    # Arrange
    redis = FakeRedis()
    consumer = _consumer(redis, Recorder())

    # Act / Assert
    assert await consumer.reclaim_pending(min_idle_ms=0) == 0
    assert redis.acked == []


async def test_a_reclaimed_message_that_fails_again_stays_pending() -> None:
    """Redelivery must not become an ack-and-lose path."""
    # Arrange: the database never recovers.
    redis = FakeRedis(stream=[("1-0", dict(MESSAGE))])
    recorder = Recorder(failures=99)
    consumer = _consumer(redis, recorder)
    await consumer.poll_once(block_ms=1)

    # Act
    processed = await consumer.reclaim_pending(min_idle_ms=0)

    # Assert: still pending, still unacknowledged, lag still real.
    assert processed == 0
    assert redis.acked == []
    assert await consumer.pending_count() == 1


async def test_pending_count_reports_what_is_waiting() -> None:
    # Arrange
    redis = FakeRedis(
        stream=[("1-0", dict(MESSAGE)), ("2-0", {**MESSAGE, "order_id": "order-2"})]
    )
    consumer = _consumer(redis, Recorder(failures=99))

    # Act
    await consumer.poll_once(block_ms=1)

    # Assert: the lag the analysis engine reads is no longer always zero.
    assert await consumer.pending_count() == 2


async def test_reclaim_only_takes_entries_idle_long_enough() -> None:
    """A message another consumer is working on right now is left alone."""
    # Arrange
    redis = FakeRedis(stream=[("1-0", dict(MESSAGE))])
    consumer = _consumer(redis, Recorder(failures=99))
    await consumer.poll_once(block_ms=1)
    redis.claims.clear()

    # Act
    await consumer.reclaim_pending()

    # Assert: the default idle threshold is passed through, not ignored.
    assert redis.claims == ["payments-1"]


async def test_the_consumer_reclaims_on_startup() -> None:
    """A restart must pick up what the previous process left behind."""
    # Arrange: a message left pending by a consumer that is now gone.
    redis = FakeRedis(stream=[("1-0", dict(MESSAGE))])
    await _consumer(redis, Recorder(failures=99)).poll_once(block_ms=1)
    assert len(redis.delivered) == 1

    # Act: a fresh consumer starts up.
    recorder = Recorder()
    fresh = _consumer(redis, recorder)
    await fresh.start()

    # Assert
    assert recorder.recorded == ["order-1"]


class LoopConsumer:
    """Records what the background loop asks of the consumer."""

    def __init__(self) -> None:
        self.polls = 0
        self.reclaims = 0
        self.pending_reads = 0

    async def poll_once(self, count: int = 16, block_ms: int = 1000) -> int:
        self.polls += 1
        await asyncio.sleep(0)
        return 0

    async def reclaim_pending(self) -> int:
        self.reclaims += 1
        return 1

    async def pending_count(self) -> int:
        self.pending_reads += 1
        return 0


async def test_the_background_loop_sweeps_the_pending_list_periodically() -> None:
    """Redelivery has to happen without anyone restarting the service."""
    # Arrange
    consumer = LoopConsumer()
    task = asyncio.create_task(
        consume_forever(consumer, polls_between_reclaims=2)  # type: ignore[arg-type]
    )

    # Act: let it run a handful of polls, then stop it.
    while consumer.polls < 6:
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert: swept roughly every second poll, and lag read every poll.
    assert consumer.reclaims >= 2, consumer.reclaims
    assert consumer.pending_reads >= consumer.reclaims


async def test_the_loop_publishes_the_pending_depth_every_poll() -> None:
    # Arrange
    consumer = LoopConsumer()
    task = asyncio.create_task(
        consume_forever(consumer, polls_between_reclaims=100)  # type: ignore[arg-type]
    )

    # Act: wait on the reads themselves, not on the polls -- the loop reads
    # the depth after each poll, so polls leads pending_reads by one.
    while consumer.pending_reads < 3:
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Assert: the metric is updated, not just available.
    assert consumer.pending_reads >= 3


async def test_the_lifespan_reclaims_before_serving() -> None:
    """A restart must not abandon what the previous process left pending.

    Driven through the app's own lifespan context: httpx's ASGITransport does
    not run ASGI lifespan events, so a test that went through a client would
    assert nothing about startup.
    """
    # Arrange: one message pending from a consumer that has gone away.
    redis = FakeRedis(stream=[("1-0", dict(MESSAGE))])
    await _consumer(redis, Recorder(failures=99)).poll_once(block_ms=1)
    assert len(redis.delivered) == 1

    recorder = Recorder()
    app = create_app(
        PaymentsDeps(
            consumer=_consumer(redis, recorder),
            repository=PaymentRepository(FakePool(), PAYMENTS_TO_POSTGRES),
        )
    )

    # Act: entering the lifespan starts the consumer, which reclaims.
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)

    # Assert: the abandoned message settled without anyone replaying it.
    assert recorder.recorded == ["order-1"]
    assert redis.acked == ["1-0"]


async def test_pending_count_is_zero_when_the_broker_reports_nothing() -> None:
    """XPENDING answers with no summary on a group that has seen no traffic."""

    # Arrange
    class NoSummaryRedis(FakeRedis):
        async def xpending(self, name: str, groupname: str) -> Any:
            return None

    # Act / Assert
    assert await _consumer(NoSummaryRedis(), Recorder()).pending_count() == 0
