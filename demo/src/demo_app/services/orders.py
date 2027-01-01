"""The orders service: three hops with three different failure modes.

- ``orders -> inventory``: synchronous; a failure becomes a 503.
- ``orders -> postgres``: 5s, no retry, no fallback; a failure becomes a 503.
- ``orders -> payments``: asynchronous over Redis Streams; a failure never
  reaches the caller and shows up as consumer lag instead.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from ..clients.http import ResilientHttpClient
from ..clients.postgres import PAYMENT_PENDING, OrderRepository
from ..clients.redis_stream import (
    PaymentRequest,
    PaymentsPublisher,
    PublishOutcome,
    republish_unsettled,
)
from ..config import (
    MAX_AMOUNT_CENTS,
    MAX_QUANTITY,
    SKU_MAX_LENGTH,
    SKU_PATTERN,
)
from ..errors import DependencyError, UpstreamRejected
from ..policies import ORDERS_TO_INVENTORY, ORDERS_TO_POSTGRES
from ..telemetry import current_trace_id
from .common import add_identity_routes, as_http_error, as_rejection

SERVICE_NAME = "orders"
CONFLICT = 409
NOT_FOUND = 404

# How often the outbox sweep looks for payments that never reached the broker.
# Short enough that a cleared fault settles inside a demo, long enough that a
# healthy stack spends almost nothing on it.
OUTBOX_SWEEP_SECONDS = 15.0

logger = logging.getLogger(__name__)


class OrderRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=SKU_MAX_LENGTH, pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=MAX_QUANTITY)
    amount_cents: int = Field(ge=0, le=MAX_AMOUNT_CENTS)


@dataclass(frozen=True, slots=True)
class OrdersDeps:
    """The orders service's peers and dependencies."""

    inventory: ResilientHttpClient
    repository: OrderRepository
    payments: PaymentsPublisher


async def sweep_outbox_forever(
    deps: OrdersDeps, interval_seconds: float = OUTBOX_SWEEP_SECONDS
) -> None:
    """Republish payments that never reached the broker, until cancelled.

    Design section 7 says this hop's failure shows as consumer lag and
    backpressure. A dropped message produces neither, so without this sweep
    the failure mode the section describes never actually occurs (issue #12).
    """
    while True:
        try:
            await republish_unsettled(deps.repository, deps.payments)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the sweep must outlive both
            logger.warning("outbox sweep failed, retrying: %s", exc)
        await asyncio.sleep(interval_seconds)


def create_app(deps: OrdersDeps, *, run_outbox: bool = True) -> FastAPI:
    """Build the orders application; tests disable the background sweep."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task: asyncio.Task[None] | None = None
        if run_outbox:
            task = asyncio.create_task(sweep_outbox_forever(deps))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="demo-orders", version="0.1.0", lifespan=lifespan)
    add_identity_routes(app, SERVICE_NAME)

    @app.post("/orders", status_code=201)
    async def place_order(
        request: OrderRequest,
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        """Place an order, at most once per idempotency key.

        A replay returns the order the first attempt wrote, with that
        attempt's payment status, and publishes nothing further. Without it a
        gateway retry under database latency produced a second order and a
        second payment for a checkout reported as failed (issue #6).
        """
        stock = await _check_stock(deps, request)
        order_id = uuid4().hex
        trace_id = current_trace_id()
        stored = await _persist(deps, order_id, request, trace_id, idempotency_key)
        replayed = str(stored.get("order_id", order_id)) != order_id
        if replayed:
            logger.info(
                "replayed checkout resolved to existing order %s",
                stored["order_id"],
            )
            return _response(stored, stock, replayed=True)
        outcome = await _queue_payment(deps, order_id, request)
        return _response(
            {**stored, "payment_status": str(outcome)}, stock, replayed=False
        )

    @app.get("/orders/{order_id}")
    async def read_order(order_id: str) -> dict[str, Any]:
        try:
            order = await deps.repository.fetch_order(order_id)
        except DependencyError as exc:
            raise as_http_error(exc, ORDERS_TO_POSTGRES) from exc
        if order is None:
            raise HTTPException(status_code=NOT_FOUND, detail="unknown order")
        return order

    return app


async def _check_stock(deps: OrdersDeps, request: OrderRequest) -> dict[str, Any]:
    """Ask inventory, which is where the trace reaches its third service."""
    try:
        stock = await deps.inventory.get_json(f"/stock/{request.sku}")
    except UpstreamRejected as exc:
        raise as_rejection(exc) from exc
    except DependencyError as exc:
        raise as_http_error(exc, ORDERS_TO_INVENTORY) from exc
    if stock["quantity"] < request.quantity:
        raise HTTPException(status_code=CONFLICT, detail="insufficient stock")
    return stock


def _response(
    stored: dict[str, Any], stock: dict[str, Any], *, replayed: bool
) -> dict[str, Any]:
    """One shape for a fresh order and a replayed one."""
    status = str(stored.get("payment_status", PAYMENT_PENDING))
    return {
        "order_id": stored["order_id"],
        "sku": stored["sku"],
        "quantity": stored["quantity"],
        "amount_cents": stored["amount_cents"],
        "stock": stock,
        "payment_queued": status == PublishOutcome.QUEUED,
        "payment_status": status,
        "replayed": replayed,
        "trace_id": stored.get("trace_id", ""),
    }


async def _persist(
    deps: OrdersDeps,
    order_id: str,
    request: OrderRequest,
    trace_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Write the order. No retry and no fallback, by design: 503 on failure.

    The row starts at ``pending``: the publish has not been attempted yet, and
    a crash between here and the publish leaves a row the sweep will pick up.
    """
    try:
        return await deps.repository.insert_order(
            order_id,
            request.sku,
            request.quantity,
            request.amount_cents,
            trace_id,
            PAYMENT_PENDING,
            idempotency_key,
        )
    except DependencyError as exc:
        raise as_http_error(exc, ORDERS_TO_POSTGRES) from exc


async def _queue_payment(
    deps: OrdersDeps, order_id: str, request: OrderRequest
) -> PublishOutcome:
    """Hand the payment to the broker. A refusal is lag, not a request error.

    Whatever the outcome, it is written to the order row: an order whose
    payment never reached the broker has to be findable afterwards, or the
    payment is simply lost (issue #12).
    """
    result = await deps.payments.publish(
        PaymentRequest(order_id=order_id, amount_cents=request.amount_cents)
    )
    if not result.queued:
        logger.warning(
            "order %s accepted with its payment %s", order_id, result.outcome
        )
    try:
        await deps.repository.set_payment_status(order_id, result.outcome)
    except DependencyError as exc:
        # The order is already written and the response is already owed. A
        # failure here only means the sweep sees `pending`, which it retries.
        logger.error(
            "could not record payment status for order %s: %s", order_id, exc.detail
        )
    return result.outcome
