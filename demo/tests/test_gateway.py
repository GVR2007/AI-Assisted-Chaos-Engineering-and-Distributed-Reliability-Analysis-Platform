"""gateway -> orders: visible failure, no fallback, bounded concurrency."""

from __future__ import annotations

import httpx

from demo_app.clients.http import ResilientHttpClient
from demo_app.policies import GATEWAY_TO_ORDERS
from demo_app.services.gateway import GatewayDeps, create_app

CHECKOUT = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}


def _app(handler) -> tuple[object, GatewayDeps]:
    orders = ResilientHttpClient(
        GATEWAY_TO_ORDERS,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://orders.test"
        ),
    )
    deps = GatewayDeps(orders=orders)
    return create_app(deps), deps


async def test_checkout_returns_the_order_the_orders_service_made(
    client_factory,
) -> None:
    # Arrange
    app, _ = _app(lambda _: httpx.Response(201, json={"order_id": "abc"}))

    # Act
    response = await client_factory(app).post("/checkout", json=CHECKOUT)

    # Assert
    assert response.status_code == 201
    assert response.json()["order"] == {"order_id": "abc"}


async def test_an_orders_timeout_surfaces_as_504_with_no_fallback_body(
    client_factory,
) -> None:
    # Arrange: every call times out, so the retry budget is spent.
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow", request=request)

    app, _ = _app(handler)

    # Act
    response = await client_factory(app).post("/checkout", json=CHECKOUT)

    # Assert: the error reaches the caller. There is no cached or default order.
    assert response.status_code == 504
    assert "order" not in response.json()
    assert calls == 2


async def test_an_orders_outage_surfaces_as_504_after_one_retry(
    client_factory,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    app, _ = _app(handler)

    response = await client_factory(app).post("/checkout", json=CHECKOUT)

    assert response.status_code == 504
    assert calls == 2


async def test_an_order_rejection_is_passed_through_unchanged(
    client_factory,
) -> None:
    # Arrange: 409 means insufficient stock, which is an answer, not an outage.
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(409, text="insufficient stock")

    app, _ = _app(handler)

    response = await client_factory(app).post("/checkout", json=CHECKOUT)

    assert response.status_code == 409
    assert calls == 1


async def test_a_malformed_checkout_is_rejected_before_any_hop(
    client_factory,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(201, json={})

    app, _ = _app(handler)

    response = await client_factory(app).post(
        "/checkout", json={"sku": "", "quantity": 0, "amount_cents": -1}
    )

    assert response.status_code == 422
    assert calls == 0


async def test_health_and_identity_do_not_touch_the_orders_hop(
    client_factory,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(201, json={})

    app, _ = _app(handler)
    client = client_factory(app)

    assert (await client.get("/healthz")).json() == {
        "status": "ok",
        "service": "gateway",
    }
    assert (await client.get("/")).json()["service"] == "gateway"
    assert calls == 0
