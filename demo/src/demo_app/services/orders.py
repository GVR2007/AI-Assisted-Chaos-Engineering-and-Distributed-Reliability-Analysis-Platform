"""The orders service: three hops with three different failure modes.

- ``orders -> inventory``: synchronous; a failure becomes a 503.
- ``orders -> postgres``: 5s, no retry, no fallback; a failure becomes a 503.
- ``orders -> payments``: asynchronous over Redis Streams; a failure never
  reaches the caller and shows up as consumer lag instead.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ..clients.http import ResilientHttpClient
from ..clients.postgres import OrderRepository
from ..clients.redis_stream import PaymentRequest, PaymentsPublisher
from ..config import SKU_MAX_LENGTH, SKU_PATTERN
from ..errors import DependencyError, UpstreamRejected
from ..policies import ORDERS_TO_INVENTORY, ORDERS_TO_POSTGRES
from ..telemetry import current_trace_id
from .common import add_identity_routes, as_http_error, as_rejection

SERVICE_NAME = "orders"
CONFLICT = 409
NOT_FOUND = 404

logger = logging.getLogger(__name__)


class OrderRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=SKU_MAX_LENGTH, pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=1000)
    amount_cents: int = Field(ge=0, le=10_000_000)


@dataclass(frozen=True, slots=True)
class OrdersDeps:
    """The orders service's peers and dependencies."""

    inventory: ResilientHttpClient
    repository: OrderRepository
    payments: PaymentsPublisher


def create_app(deps: OrdersDeps) -> FastAPI:
    """Build the orders application around its dependencies."""
    app = FastAPI(title="demo-orders", version="0.1.0")
    add_identity_routes(app, SERVICE_NAME)

    @app.post("/orders", status_code=201)
    async def place_order(request: OrderRequest) -> dict[str, Any]:
        stock = await _check_stock(deps, request)
        order_id = uuid4().hex
        trace_id = current_trace_id()
        await _persist(deps, order_id, request, trace_id)
        queued = await _queue_payment(deps, order_id, request)
        return {
            "order_id": order_id,
            "sku": request.sku,
            "quantity": request.quantity,
            "amount_cents": request.amount_cents,
            "stock": stock,
            "payment_queued": queued,
            "trace_id": trace_id,
        }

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


async def _persist(
    deps: OrdersDeps, order_id: str, request: OrderRequest, trace_id: str
) -> None:
    """Write the order. No retry and no fallback, by design: 503 on failure."""
    try:
        await deps.repository.insert_order(
            order_id, request.sku, request.quantity, request.amount_cents, trace_id
        )
    except DependencyError as exc:
        raise as_http_error(exc, ORDERS_TO_POSTGRES) from exc


async def _queue_payment(
    deps: OrdersDeps, order_id: str, request: OrderRequest
) -> bool:
    """Hand the payment to the broker. A refusal is lag, not a request error."""
    message_id = await deps.payments.publish(
        PaymentRequest(order_id=order_id, amount_cents=request.amount_cents)
    )
    if message_id is None:
        logger.warning("order %s accepted with its payment unqueued", order_id)
    return message_id is not None
