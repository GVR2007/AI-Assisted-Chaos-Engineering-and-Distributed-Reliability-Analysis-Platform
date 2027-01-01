"""The asynchronous ``orders -> payments`` hop, over Redis Streams.

Section 7 makes this hop asynchronous on purpose: when payments is faulted the
symptom must be consumer lag and backpressure, not request errors. So the
publisher never raises into the request path, and the consumer is a separate
loop that leaves a message pending whenever its write failed.

One message is acknowledged without being written: one whose fields cannot be
decoded at all. Retrying it would pend for ever, so it is dropped loudly, at
ERROR, rather than blocking the entries behind it.

No HTTP headers exist on this hop, so the W3C trace context travels as a field
of the message and the consumer continues the producing trace.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from opentelemetry import trace

from ..config import PAYMENTS_GROUP, PAYMENTS_STREAM
from ..errors import DependencyError, DependencyTimeout, DependencyUnavailable
from ..execute import call_with_policy
from ..policies import HopPolicy
from ..telemetry import extract_trace_context, inject_trace_context

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer("demo_app.payments")

# Bounds the stream so an unconsumed backlog cannot exhaust Redis memory.
STREAM_MAX_LENGTH = 10_000

# How long an entry must sit unacknowledged before another poll may take it
# over. Long enough that a message being worked on right now is left alone,
# short enough that a cleared fault settles within a demo (issue #10).
RECLAIM_MIN_IDLE_MS = 30_000
RECLAIM_BATCH = 16

# One new-message read: how many entries at most, and how long to wait on
# an empty stream before returning so the loop can sweep and report.
POLL_BATCH = 16
POLL_BLOCK_MS = 1000
RECLAIM_START_ID = "0-0"

# Redis answers a read against a group that does not exist with NOGROUP. The
# demo cache runs without persistence, so a restart drops the group and every
# read fails this way until something recreates it (issue #11).
GROUP_MISSING_MARKER = "NOGROUP"

# How many unsettled orders one outbox sweep republishes.
OUTBOX_BATCH = 50
GROUP_EXISTS_MARKER = "BUSYGROUP"


class StreamRedisLike(Protocol):
    """The slice of ``redis.asyncio.Redis`` the stream hop uses."""

    async def xadd(
        self, name: str, fields: dict[str, Any], maxlen: int | None = None, approximate: bool = True
    ) -> Any: ...

    async def xgroup_create(
        self, name: str, groupname: str, id: str = "$", mkstream: bool = False
    ) -> Any: ...

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> Any: ...

    async def xack(self, name: str, groupname: str, *ids: Any) -> Any: ...

    async def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str = "0-0",
        count: int | None = None,
        justid: bool = False,
    ) -> Any: ...

    async def xpending(self, name: str, groupname: str) -> Any: ...


class PublishOutcome(StrEnum):
    """What became of one attempt to hand a payment to the broker.

    The distinction matters: with the cache *stopped* nothing is ever
    delivered, but with the cache *paused* the call times out and the message
    is in the stream once it is unpaused. Calling both "not queued" would
    either lose a payment or duplicate one (issue #12).
    """

    QUEUED = "queued"
    """The broker took it and named it."""

    REFUSED = "unqueued"
    """The broker answered, refusing. Nothing was delivered."""

    UNKNOWN = "unknown"
    """The clock ran out. It may or may not have landed."""


@dataclass(frozen=True, slots=True)
class PublishResult:
    """The outcome of a publish, and the message id when there is one."""

    outcome: PublishOutcome
    message_id: str | None = None

    @property
    def queued(self) -> bool:
        return self.outcome is PublishOutcome.QUEUED


#: Outcomes an outbox sweep should try again. UNKNOWN is included because the
#: payments table dedupes on order_id, so a message that did land is recorded
#: once however many times it is sent.
RETRYABLE_OUTCOMES: frozenset[PublishOutcome] = frozenset(
    {PublishOutcome.REFUSED, PublishOutcome.UNKNOWN}
)


@dataclass(frozen=True, slots=True)
class PaymentRequest:
    """One payment asked for by the orders service."""

    order_id: str
    amount_cents: int

    def to_fields(self) -> dict[str, str]:
        fields = {"order_id": self.order_id, "amount_cents": str(self.amount_cents)}
        return inject_trace_context(fields)

    @classmethod
    def from_fields(cls, fields: dict[str, str]) -> PaymentRequest:
        return cls(
            order_id=fields["order_id"],
            amount_cents=int(fields["amount_cents"]),
        )


class PaymentsPublisher:
    """Publishes payment requests without ever failing the caller's request."""

    def __init__(
        self,
        redis: StreamRedisLike,
        policy: HopPolicy,
        stream: str = PAYMENTS_STREAM,
    ) -> None:
        self._redis = redis
        self._policy = policy
        self._stream = stream

    @property
    def policy(self) -> HopPolicy:
        return self._policy

    async def publish(self, request: PaymentRequest) -> PublishResult:
        """Hand the payment to the broker and report what became of it.

        The failure is recorded and returned, never raised: this hop's failure
        mode is backpressure, so the order still succeeds. A timeout is
        reported as UNKNOWN rather than REFUSED, because a paused cache times
        the call out and still has the message afterwards.
        """

        async def attempt() -> Any:
            try:
                return await self._redis.xadd(
                    self._stream,
                    request.to_fields(),
                    maxlen=STREAM_MAX_LENGTH,
                    approximate=True,
                )
            except DependencyError:
                raise
            except Exception as exc:  # noqa: BLE001 - driver errors vary by client
                raise DependencyUnavailable(self._policy.name, str(exc)) from exc

        try:
            message_id = await call_with_policy(self._policy, attempt)
        except DependencyTimeout as exc:
            logger.warning(
                "payment publish timed out, delivery unknown, order proceeds: %s",
                exc.detail,
            )
            return PublishResult(PublishOutcome.UNKNOWN)
        except DependencyError as exc:
            logger.warning(
                "payment publish refused, order proceeds: %s", exc.detail
            )
            return PublishResult(PublishOutcome.REFUSED)
        return PublishResult(PublishOutcome.QUEUED, _as_text(message_id))


class PaymentsConsumer:
    """Drains the payments stream into the demo-app Postgres."""

    def __init__(
        self,
        redis: StreamRedisLike,
        record: Any,
        stream: str = PAYMENTS_STREAM,
        group: str = PAYMENTS_GROUP,
        consumer_name: str = "payments-1",
    ) -> None:
        self._redis = redis
        self._record = record
        self._stream = stream
        self._group = group
        self._consumer_name = consumer_name

    async def ensure_group(self) -> None:
        """Create the consumer group, tolerating one that already exists."""
        try:
            await self._redis.xgroup_create(
                self._stream, self._group, id="0", mkstream=True
            )
        except Exception as exc:  # noqa: BLE001 - BUSYGROUP is the normal case
            if GROUP_EXISTS_MARKER not in str(exc):
                raise

    async def start(self) -> int:
        """Create the group, then take over whatever a past life left pending.

        A restart used to abandon every unacknowledged message: the consumer
        read only new entries, so a fault that failed one write kept it
        pending for good (issue #10).
        """
        await self.ensure_group()
        return await self.reclaim_pending(min_idle_ms=0)

    async def pending_count(self) -> int:
        """How many entries are delivered but not acknowledged.

        This is the lag design section 7 names as this hop's symptom, and it
        read zero while a message sat pending for ever.
        """
        summary = await self._redis.xpending(self._stream, self._group)
        if not summary:
            return 0
        return int(summary["pending"])

    async def reclaim_pending(
        self,
        min_idle_ms: int = RECLAIM_MIN_IDLE_MS,
        count: int = RECLAIM_BATCH,
    ) -> int:
        """Take over pending entries and try them again.

        A message that fails again is left pending exactly as before, so this
        is a redelivery path and never an acknowledge-and-lose one.
        """
        _cursor, messages, *_rest = await self._redis.xautoclaim(
            self._stream,
            self._group,
            self._consumer_name,
            min_idle_time=min_idle_ms,
            start_id=RECLAIM_START_ID,
            count=count,
        )
        processed = 0
        for message_id, fields in messages or []:
            if await self._handle(message_id, _decode_fields(fields)):
                processed += 1
        if processed:
            logger.info("redelivered %d pending payment message(s)", processed)
        return processed

    async def poll_once(
        self, count: int = POLL_BATCH, block_ms: int = POLL_BLOCK_MS
    ) -> int:
        """Read one batch and return how many messages were processed.

        A group that has gone missing is recreated and the poll returns
        empty-handed, so the next one makes progress. Any other broker
        failure is raised: only this one case is recoverable here.
        """
        try:
            batches = await self._redis.xreadgroup(
                self._group,
                self._consumer_name,
                {self._stream: ">"},
                count=count,
                block=block_ms,
            )
        except Exception as exc:  # noqa: BLE001 - driver errors vary by client
            if GROUP_MISSING_MARKER not in str(exc):
                raise
            logger.error(
                "consumer group %s is gone, recreating it: no payment settles"
                " until it is back",
                self._group,
            )
            await self.ensure_group()
            return 0
        processed = 0
        for _stream, messages in batches or []:
            for message_id, fields in messages:
                if await self._handle(message_id, _decode_fields(fields)):
                    processed += 1
        return processed

    async def _handle(self, message_id: Any, fields: dict[str, str]) -> bool:
        try:
            request = PaymentRequest.from_fields(fields)
        except (KeyError, ValueError):
            logger.error("discarding unreadable payment message %s", message_id)
            await self._redis.xack(self._stream, self._group, message_id)
            return False
        context = extract_trace_context(fields)
        with _tracer.start_as_current_span("payments.process", context=context) as span:
            span.set_attribute("demo.order_id", request.order_id)
            trace_id = format(span.get_span_context().trace_id, "032x")
            try:
                await self._record(request, trace_id)
            except DependencyError as exc:
                # Not acknowledged: the message stays pending and the lag the
                # analysis engine reads is real.
                logger.warning("payment not recorded, leaving pending: %s", exc.detail)
                return False
        await self._redis.xack(self._stream, self._group, message_id)
        return True


def _as_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


def _decode_fields(fields: Any) -> dict[str, str]:
    return {_as_text(key): _as_text(value) for key, value in dict(fields).items()}


async def republish_unsettled(
    repository: Any, publisher: PaymentsPublisher, limit: int = OUTBOX_BATCH
) -> int:
    """Send again every payment an order recorded as not settled.

    The outbox half of issue #12. A refused publish used to vanish: no
    outbox, no retry, no reconciliation, and nothing on the order row to find
    it by. A send that fails again leaves the row untouched, so the next
    sweep picks it up rather than marking it done.
    """
    unsettled = await repository.unsettled_orders(limit)
    republished = 0
    for order in unsettled:
        result = await publisher.publish(
            PaymentRequest(
                order_id=str(order["order_id"]),
                amount_cents=int(order["amount_cents"]),
            )
        )
        if not result.queued:
            continue
        await repository.set_payment_status(
            str(order["order_id"]), PublishOutcome.QUEUED
        )
        republished += 1
    if republished:
        logger.info("republished %d unsettled payment(s)", republished)
    return republished
