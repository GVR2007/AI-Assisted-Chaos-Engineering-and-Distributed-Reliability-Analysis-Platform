"""The gateway: the service a client is meant to call.

Orders, inventory and payments publish a host port too, for the smoke script
and for inspecting a fault by hand. Nothing in the demo calls them that way,
and every published port binds loopback.

Its single dependency hop is ``gateway -> orders``, fixed by section 7 at a 2s
timeout, one retry at 200ms backoff, no fallback and a concurrency limit of 50.
No fallback is deliberate: the error reaches the caller, so a fault is visible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from pydantic import BaseModel, Field

from ..clients.http import ResilientHttpClient
from ..config import (
    MAX_AMOUNT_CENTS,
    MAX_QUANTITY,
    SKU_MAX_LENGTH,
    SKU_PATTERN,
)
from ..errors import DependencyError, UpstreamRejected
from ..policies import GATEWAY_TO_ORDERS
from ..telemetry import current_trace_id
from .common import add_identity_routes, as_http_error, as_rejection

SERVICE_NAME = "gateway"

# Sent with every attempt of one checkout, so the retry this hop is allowed
# cannot become a second order (issue #6). The header name is the de facto
# standard one.
IDEMPOTENCY_HEADER = "Idempotency-Key"


class CheckoutRequest(BaseModel):
    """What a client asks the gateway for."""

    sku: str = Field(min_length=1, max_length=SKU_MAX_LENGTH, pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=MAX_QUANTITY)
    amount_cents: int = Field(ge=0, le=MAX_AMOUNT_CENTS)


@dataclass(frozen=True, slots=True)
class GatewayDeps:
    """The gateway's peers. Injected so tests need no running orders service."""

    orders: ResilientHttpClient


def create_app(deps: GatewayDeps) -> FastAPI:
    """Build the gateway application around its dependencies."""
    app = FastAPI(title="demo-gateway", version="0.1.0")
    add_identity_routes(app, SERVICE_NAME)

    @app.post("/checkout", status_code=201)
    async def checkout(request: CheckoutRequest) -> dict[str, Any]:
        """Place an order. One request, one trace, three services.

        The idempotency key is minted here, once, and sent with both attempts
        of the retry section 7 allows. Minting it per attempt -- or letting
        orders mint the order id -- is what produced two orders and two
        payments for one checkout under database latency.
        """
        headers = {IDEMPOTENCY_HEADER: uuid4().hex}
        try:
            order = await deps.orders.post_json(
                "/orders", request.model_dump(), headers
            )
        except UpstreamRejected as exc:
            raise as_rejection(exc) from exc
        except DependencyError as exc:
            raise as_http_error(exc, GATEWAY_TO_ORDERS) from exc
        return {"trace_id": current_trace_id(), "order": order}

    return app
