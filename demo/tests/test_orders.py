"""orders: a 503 from Postgres, a 503 from inventory, and silence from payments."""

from __future__ import annotations

import httpx

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.policies import ORDERS_TO_INVENTORY, ORDERS_TO_PAYMENTS, ORDERS_TO_POSTGRES
from demo_app.services.orders import OrdersDeps, create_app
from fakes import FakePool, FakeRedis

ORDER = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
STOCK_OK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}


def _deps(
    *,
    stock: httpx.Response | None = None,
    pool: FakePool | None = None,
    redis: FakeRedis | None = None,
) -> tuple[OrdersDeps, FakePool, FakeRedis]:
    pool = pool or FakePool()
    redis = redis or FakeRedis()
    inventory = ResilientHttpClient(
        ORDERS_TO_INVENTORY,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: stock or httpx.Response(200, json=STOCK_OK)
            ),
            base_url="http://inventory.test",
        ),
    )
    deps = OrdersDeps(
        inventory=inventory,
        repository=OrderRepository(pool, ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
    )
    return deps, pool, redis


async def test_a_placed_order_is_written_and_its_payment_queued(
    client_factory,
) -> None:
    # Arrange
    deps, pool, redis = _deps()

    # Act
    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    # Assert
    body = response.json()
    assert response.status_code == 201
    assert body["payment_queued"] is True
    assert body["payment_status"] == "queued"
    assert body["stock"] == STOCK_OK
    # Two writes: the row, then the payment outcome recorded on it (issue #12).
    assert [call[0] for call in pool.calls] == ["fetchrow", "execute"]
    assert "payment_status" in pool.calls[1][1]
    assert len(redis.stream) == 1
    assert redis.stream[0][1]["order_id"] == body["order_id"]


async def test_a_postgres_failure_returns_503_with_exactly_one_attempt(
    client_factory,
) -> None:
    # Arrange: the hop has no retry and no fallback, by design.
    pool = FakePool(error=OSError("connection refused"))
    deps, _, redis = _deps(pool=pool)

    # Act
    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    # Assert
    assert response.status_code == 503
    assert len(pool.calls) == 1
    # The order never existed, so no payment was queued for it.
    assert redis.stream == []


async def test_a_payments_outage_does_not_fail_the_order(client_factory) -> None:
    # Arrange: the broker refuses every publish.
    redis = FakeRedis(error=ConnectionError("redis down"))
    deps, pool, _ = _deps(redis=redis)

    # Act
    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    # Assert: the asynchronous hop shows as an unqueued payment, not an error.
    assert response.status_code == 201
    assert response.json()["payment_queued"] is False
    # The row records the refusal, so the outbox sweep can find it later.
    assert response.json()["payment_status"] == "unqueued"
    assert [call[0] for call in pool.calls] == ["fetchrow", "execute"]
    assert pool.calls[1][2][1] == "unqueued"


async def test_an_inventory_outage_returns_503(client_factory) -> None:
    deps, pool, _ = _deps(stock=httpx.Response(503))

    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    assert response.status_code == 503
    assert pool.calls == []


async def test_an_unknown_sku_is_passed_through_as_404(client_factory) -> None:
    deps, pool, _ = _deps(stock=httpx.Response(404, text="unknown sku"))

    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    assert response.status_code == 404
    assert pool.calls == []


async def test_insufficient_stock_is_a_409_before_anything_is_written(
    client_factory,
) -> None:
    short = {"sku": "demo-widget", "quantity": 1, "source": "redis"}
    deps, pool, redis = _deps(stock=httpx.Response(200, json=short))

    response = await client_factory(create_app(deps)).post("/orders", json=ORDER)

    assert response.status_code == 409
    assert pool.calls == []
    assert redis.stream == []


async def test_an_order_can_be_read_back(client_factory) -> None:
    stored = {
        "order_id": "abc",
        "sku": "demo-widget",
        "quantity": 2,
        "amount_cents": 1999,
        "trace_id": "",
    }
    deps, _, _ = _deps(pool=FakePool(row=stored))

    response = await client_factory(create_app(deps)).get("/orders/abc")

    assert response.status_code == 200
    assert response.json() == stored


async def test_an_unknown_order_is_404(client_factory) -> None:
    deps, _, _ = _deps(pool=FakePool(row=None))

    response = await client_factory(create_app(deps)).get("/orders/missing")

    assert response.status_code == 404


async def test_reading_an_order_while_postgres_is_down_is_503(client_factory) -> None:
    deps, _, _ = _deps(pool=FakePool(error=OSError("down")))

    response = await client_factory(create_app(deps)).get("/orders/abc")

    assert response.status_code == 503
