"""The payments service: an HTTP face over a Redis Streams consumer.

Nothing calls payments synchronously. It drains the stream the orders service
publishes to, which is why faulting it produces consumer lag and a growing
pending list rather than failed checkouts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException

from .. import metrics
from ..clients.postgres import PaymentRepository
from ..clients.redis_stream import PaymentRequest, PaymentsConsumer
from ..errors import DependencyError
from ..policies import PAYMENTS_TO_POSTGRES
from .common import add_identity_routes, as_http_error

SERVICE_NAME = "payments"
NOT_FOUND = 404
POLL_ERROR_BACKOFF_SECONDS = 1.0

# How many new-message polls pass between sweeps of the pending list. The
# sweep costs one round trip, so it is not worth doing on every poll, but a
# fault that clears must settle within a demo (issue #10).
POLLS_BETWEEN_RECLAIMS = 10

# A single failed poll is ordinary -- a restarting cache, a dropped socket.
# This many in a row is an outage, and says so at ERROR rather than burying
# it among warnings (issue #11).
CONSECUTIVE_FAILURES_BEFORE_ERROR = 3

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PaymentsDeps:
    """The consumer that drains the stream and the table it writes to."""

    consumer: PaymentsConsumer
    repository: PaymentRepository


def make_recorder(repository: PaymentRepository) -> Any:
    """Build the callback the consumer uses to settle one payment."""

    async def record(request: PaymentRequest, trace_id: str) -> None:
        await repository.record_payment(
            request.order_id, request.amount_cents, "settled", trace_id
        )

    return record


async def consume_forever(
    consumer: PaymentsConsumer, *, polls_between_reclaims: int = POLLS_BETWEEN_RECLAIMS
) -> None:
    """Poll the stream until cancelled, surviving transient broker failures.

    Every ``polls_between_reclaims`` polls it also sweeps the pending list,
    so a message a cleared fault left behind is retried rather than abandoned,
    and publishes the pending depth as a metric.
    """
    polls = 0
    failures = 0
    while True:
        try:
            await consumer.poll_once()
            polls += 1
            if failures:
                logger.info("payments poll recovered after %d failure(s)", failures)
                failures = 0
            if polls % polls_between_reclaims == 0:
                reclaimed = await consumer.reclaim_pending()
                if reclaimed:
                    metrics.payments_reclaimed().add(reclaimed)
            metrics.payments_pending().set(await consumer.pending_count())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must outlive Redis
            failures += 1
            metrics.payments_poll_failures().add(1)
            if failures >= CONSECUTIVE_FAILURES_BEFORE_ERROR:
                logger.error(
                    "payments poll has failed %d times in a row, no payment is"
                    " settling: %s",
                    failures,
                    exc,
                )
            else:
                logger.warning("payments poll failed, retrying: %s", exc)
            await asyncio.sleep(POLL_ERROR_BACKOFF_SECONDS)


def create_app(deps: PaymentsDeps, *, run_consumer: bool = True) -> FastAPI:
    """Build the payments application; tests disable the background loop."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task: asyncio.Task[None] | None = None
        if run_consumer:
            # Never fatal: wiring.py promises a service starts even when its
            # dependencies are faulted, and a payments process that refuses to
            # boot takes /healthz down with it (issue #11). The loop recreates
            # the group on its own once the cache answers again.
            try:
                await deps.consumer.start()
            except Exception as exc:  # noqa: BLE001 - the cache may be down
                logger.error(
                    "payments started without its consumer group, no payment"
                    " will settle until the cache answers: %s",
                    exc,
                )
            task = asyncio.create_task(consume_forever(deps.consumer))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="demo-payments", version="0.1.0", lifespan=lifespan)
    add_identity_routes(app, SERVICE_NAME)

    @app.get("/payments/{order_id}")
    async def read_payment(order_id: str) -> dict[str, Any]:
        try:
            payment = await deps.repository.fetch_payment(order_id)
        except DependencyError as exc:
            raise as_http_error(exc, PAYMENTS_TO_POSTGRES) from exc
        if payment is None:
            raise HTTPException(status_code=NOT_FOUND, detail="unknown payment")
        return payment

    return app
