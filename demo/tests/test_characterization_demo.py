"""The behaviour that must survive the remediation of issues #6-#15.

Written and committed green *before* any fix, as a contract. Section 7 of the
design fixes four hops; a remediation that quietly retunes one of them, or
that turns a degrading path into a breaking one, changes the demo's meaning
rather than fixing a defect. Every assertion here pins behaviour that was
already correct, so any of them changing colour means a fix went too far.

These tests are not edited by a fix. If one has to change, the fix is wrong.
"""

from __future__ import annotations

import httpx

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository, StockRepository
from demo_app.clients.redis_cache import StockCache
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_POSTGRES,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
    Delivery,
    FailureMode,
)
from demo_app.services import gateway, inventory, orders
from fakes import FakePool, FakeRedis

ORDER = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
STOCK_OK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}


# --------------------------------------------------------------------------
# The four hops section 7 fixes. These numbers are a design parameter, not a
# tuning knob: issue #6 is explicitly *not* to be fixed by widening them.
# --------------------------------------------------------------------------


def test_gateway_to_orders_keeps_the_values_section_7_fixes() -> None:
    assert GATEWAY_TO_ORDERS.timeout_seconds == 2.0
    assert GATEWAY_TO_ORDERS.retries == 1
    assert GATEWAY_TO_ORDERS.backoff_seconds == 0.2
    assert GATEWAY_TO_ORDERS.fallback is None
    assert GATEWAY_TO_ORDERS.concurrency_limit == 50
    assert GATEWAY_TO_ORDERS.failure_mode is FailureMode.PROPAGATE


def test_orders_to_postgres_keeps_the_values_section_7_fixes() -> None:
    assert ORDERS_TO_POSTGRES.timeout_seconds == 5.0
    assert ORDERS_TO_POSTGRES.retries == 0
    assert ORDERS_TO_POSTGRES.fallback is None
    assert ORDERS_TO_POSTGRES.failure_mode is FailureMode.PROPAGATE


def test_orders_to_payments_stays_asynchronous_backpressure() -> None:
    assert ORDERS_TO_PAYMENTS.delivery is Delivery.ASYNCHRONOUS
    assert ORDERS_TO_PAYMENTS.failure_mode is FailureMode.BACKPRESSURE
    assert ORDERS_TO_PAYMENTS.fallback is None


def test_inventory_to_redis_keeps_its_500ms_postgres_fallback() -> None:
    assert INVENTORY_TO_REDIS.timeout_seconds == 0.5
    assert INVENTORY_TO_REDIS.retries == 0
    assert INVENTORY_TO_REDIS.failure_mode is FailureMode.FALLBACK
    assert INVENTORY_TO_REDIS.fallback == "postgres"


# --------------------------------------------------------------------------
# The user-visible contract of each failure mode.
# --------------------------------------------------------------------------


def _orders_deps(
    *, pool: FakePool | None = None, redis: FakeRedis | None = None
) -> orders.OrdersDeps:
    return orders.OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, json=STOCK_OK)
                ),
                base_url="http://inventory.test",
            ),
        ),
        repository=OrderRepository(pool or FakePool(), ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(redis or FakeRedis(), ORDERS_TO_PAYMENTS),
    )


async def test_a_healthy_checkout_still_traverses_three_services(
    client_factory,
) -> None:
    """gateway -> orders -> inventory, which is the acceptance criterion."""
    # Arrange: a real orders app behind the gateway, a stubbed inventory.
    orders_app = orders.create_app(_orders_deps())
    gateway_app = gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=orders_app),
                    base_url="http://orders.test",
                ),
            )
        )
    )

    # Act
    response = await client_factory(gateway_app).post("/checkout", json=ORDER)

    # Assert: inventory's reading reached the client through both hops.
    body = response.json()
    assert response.status_code == 201
    assert body["order"]["stock"] == STOCK_OK


async def test_a_postgres_failure_in_orders_still_propagates_as_503(
    client_factory,
) -> None:
    # Arrange
    deps = _orders_deps(pool=FakePool(error=OSError("postgres is down")))

    # Act
    response = await client_factory(orders.create_app(deps)).post(
        "/orders", json=ORDER
    )

    # Assert
    assert response.status_code == 503


async def test_a_broker_refusal_still_leaves_the_order_successful(
    client_factory,
) -> None:
    """Backpressure, not an error: the checkout succeeds even so."""
    # Arrange
    deps = _orders_deps(redis=FakeRedis(error=OSError("broker is down")))

    # Act
    response = await client_factory(orders.create_app(deps)).post(
        "/orders", json=ORDER
    )

    # Assert
    assert response.status_code == 201


async def test_a_cache_failure_in_inventory_still_degrades_instead_of_breaking(
    client_factory,
) -> None:
    # Arrange: the cache is down, Postgres still answers.
    deps = inventory.InventoryDeps(
        cache=StockCache(FakeRedis(error=OSError("cache is down")), INVENTORY_TO_REDIS),
        repository=StockRepository(FakePool(value=42), INVENTORY_TO_POSTGRES),
    )

    # Act
    response = await client_factory(inventory.create_app(deps)).get(
        "/stock/demo-widget"
    )

    # Assert: a 200 from the fallback source, not a 5xx.
    assert response.status_code == 200
    assert response.json()["quantity"] == 42
    assert response.json()["source"] == inventory.SOURCE_FALLBACK


async def test_losing_both_the_cache_and_its_fallback_is_still_a_503(
    client_factory,
) -> None:
    # Arrange
    deps = inventory.InventoryDeps(
        cache=StockCache(FakeRedis(error=OSError("cache is down")), INVENTORY_TO_REDIS),
        repository=StockRepository(
            FakePool(error=OSError("postgres is down")), INVENTORY_TO_POSTGRES
        ),
    )

    # Act
    response = await client_factory(inventory.create_app(deps)).get(
        "/stock/demo-widget"
    )

    # Assert
    assert response.status_code == 503
