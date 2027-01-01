"""Issue #13: a user-controlled sku must never shape an internal URL path.

`orders` builds `/stock/{sku}` by interpolation. Without a constraint, `#`
truncates the path, `?` turns the rest into a query string and `../` walks to
a different endpoint entirely — each of which checks the stock of something
other than the sku that is then persisted.
"""

from __future__ import annotations

import httpx
import pytest

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.policies import ORDERS_TO_INVENTORY, ORDERS_TO_PAYMENTS, ORDERS_TO_POSTGRES
from demo_app.services import gateway, orders
from fakes import FakePool, FakeRedis

STOCK_OK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}

# Each of these was verified against the unfixed service with httpx.
PATH_SHAPING_SKUS = [
    "demo-widget#zz",      # the fragment truncates: /stock/demo-widget
    "demo-widget?x",       # the rest becomes a query string
    "../healthz",          # resolves to a different inventory endpoint
    "demo widget",         # a raw space in a path
    "demo/widget",         # an extra path segment
    "demo%2fwidget",       # a pre-encoded separator
]


def _orders_app_recording_paths() -> tuple[object, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=STOCK_OK)

    deps = orders.OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                base_url="http://inventory.test",
            ),
        ),
        repository=OrderRepository(FakePool(), ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(FakeRedis(), ORDERS_TO_PAYMENTS),
    )
    return orders.create_app(deps), seen


@pytest.mark.parametrize("sku", PATH_SHAPING_SKUS)
async def test_orders_refuses_a_sku_that_could_shape_the_stock_url(
    client_factory, sku: str
) -> None:
    # Arrange
    app, requested_paths = _orders_app_recording_paths()

    # Act
    response = await client_factory(app).post(
        "/orders", json={"sku": sku, "quantity": 1, "amount_cents": 100}
    )

    # Assert: refused before any call to inventory, and nothing persisted.
    assert response.status_code == 422
    assert requested_paths == []


@pytest.mark.parametrize("sku", PATH_SHAPING_SKUS)
async def test_the_gateway_refuses_the_same_skus_at_the_edge(
    client_factory, sku: str
) -> None:
    # Arrange: orders would accept anything; the gateway must not forward it.
    forwarded: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        forwarded.append(request.url.path)
        return httpx.Response(201, json={"order_id": "abc"})

    app = gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                gateway.GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.MockTransport(handler),
                    base_url="http://orders.test",
                ),
            )
        )
    )

    # Act
    response = await client_factory(app).post(
        "/checkout", json={"sku": sku, "quantity": 1, "amount_cents": 100}
    )

    # Assert
    assert response.status_code == 422
    assert forwarded == []


async def test_an_ordinary_sku_is_still_accepted(client_factory) -> None:
    """The constraint must not break the skus the demo actually seeds."""
    # Arrange
    app, requested_paths = _orders_app_recording_paths()
    client = client_factory(app)

    # Act / Assert
    for sku in ("demo-widget", "demo-gadget", "demo-sprocket", "SKU_123"):
        response = await client.post(
            "/orders", json={"sku": sku, "quantity": 1, "amount_cents": 100}
        )
        assert response.status_code == 201, sku
    assert requested_paths == [
        "/stock/demo-widget",
        "/stock/demo-gadget",
        "/stock/demo-sprocket",
        "/stock/SKU_123",
    ]


async def test_the_two_services_enforce_the_same_request_bounds() -> None:
    """The gateway must not accept an order that orders would refuse.

    Both models read the same constants, so this asserts they really do --
    a duplicated literal was how they could drift.
    """
    # Arrange
    from demo_app.services.gateway import CheckoutRequest
    from demo_app.services.orders import OrderRequest

    def bounds(model: type) -> dict[str, str]:
        # Compared by repr: pydantic's constraint objects do not define
        # equality, so identical constraints are different instances.
        return {
            name: f"{field.annotation} {sorted(repr(m) for m in field.metadata)}"
            for name, field in model.model_fields.items()
        }

    # Assert
    assert bounds(CheckoutRequest) == bounds(OrderRequest)
