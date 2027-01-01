"""Issue #6: a gateway retry must not duplicate an order or its payment.

`POST /orders` was not idempotent and `order_id` was minted fresh per
attempt. The gateway allows 2s with one retry, but the orders path can take
1s (inventory) + 5s (postgres) + 1s (publish), and uvicorn does not cancel
the first handler when the gateway gives up. Reproduced with a 2.5-3s
Postgres delay: the client receives 504 and **two order rows are inserted and
two payments queued**. Injecting database latency is the single most likely
thing to demo, so it silently double-charges orders reported as failed.

The 2s timeout and the single retry are fixed by design section 7, so
retuning them is not available -- and test_characterization_demo.py pins
them. The fix is an idempotency key that is stable across both attempts,
deduplicated in orders.

The race itself is not reproduced here: httpx's ASGITransport runs the callee
in the caller's own task, so a client-side timeout cancels the handler, which
real uvicorn does not. These tests assert the two properties that make the
race harmless instead -- one key for both attempts, and one row per key.
"""

from __future__ import annotations

from typing import Any

import httpx

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
)
from demo_app.services import gateway, orders
from fakes import FakeRedis

CHECKOUT = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
STOCK_OK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}
IDEMPOTENCY_HEADER = "idempotency-key"


class UniqueKeyPool:
    """A pool that models the orders table's unique idempotency_key.

    The demo suite runs without Docker, so the constraint is modelled here
    rather than enforced by a server: an insert for a key that is already
    present returns the existing row, exactly as the ON CONFLICT clause does.
    """

    def __init__(self) -> None:
        self.by_key: dict[str, dict[str, Any]] = {}
        self.insert_attempts = 0

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "INSERT INTO orders" in query:
            self.insert_attempts += 1
            order_id, sku, quantity, amount_cents, trace_id, status, key = args
            existing = self.by_key.get(key)
            if existing is not None:
                return dict(existing)
            row = {
                "order_id": order_id,
                "sku": sku,
                "quantity": quantity,
                "amount_cents": amount_cents,
                "trace_id": trace_id,
                "payment_status": status,
            }
            self.by_key[key] = row
            return dict(row)
        return None

    async def fetchval(self, query: str, *args: Any) -> Any:
        return None

    async def fetch(self, query: str, *args: Any) -> Any:
        return []

    async def execute(self, query: str, *args: Any) -> Any:
        if "UPDATE orders SET payment_status" in query:
            order_id, status = args
            for row in self.by_key.values():
                if row["order_id"] == order_id:
                    row["payment_status"] = status
        return "OK"


def _orders_app(pool: UniqueKeyPool, redis: FakeRedis):
    deps = orders.OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, json=STOCK_OK)
                ),
                base_url="http://inventory.test",
            ),
        ),
        repository=OrderRepository(pool, ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
    )
    return orders.create_app(deps, run_outbox=False)


# --------------------------------------------------------------------------
# The gateway sends one key for both attempts.
# --------------------------------------------------------------------------


async def test_both_gateway_attempts_carry_the_same_idempotency_key(
    client_factory,
) -> None:
    """The key must be minted once per checkout, not once per attempt."""
    # Arrange: the first attempt times out, so the retry budget is used.
    seen: list[str] = []
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen.append(request.headers.get(IDEMPOTENCY_HEADER, ""))
        if attempts == 1:
            raise httpx.ReadTimeout("orders is slow", request=request)
        return httpx.Response(201, json={"order_id": "abc"})

    app = gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.MockTransport(handler),
                    base_url="http://orders.test",
                ),
            )
        )
    )

    # Act
    response = await client_factory(app).post("/checkout", json=CHECKOUT)

    # Assert: two attempts, one key.
    assert response.status_code == 201
    assert len(seen) == 2, seen
    assert seen[0] != ""
    assert seen[0] == seen[1]


async def test_two_checkouts_get_different_idempotency_keys(client_factory) -> None:
    """The control: a shared key would collapse unrelated orders into one."""
    # Arrange
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get(IDEMPOTENCY_HEADER, ""))
        return httpx.Response(201, json={"order_id": "abc"})

    app = gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.MockTransport(handler),
                    base_url="http://orders.test",
                ),
            )
        )
    )
    client = client_factory(app)

    # Act
    await client.post("/checkout", json=CHECKOUT)
    await client.post("/checkout", json=CHECKOUT)

    # Assert
    assert len(set(seen)) == 2, seen


# --------------------------------------------------------------------------
# Orders writes one row and queues one payment per key.
# --------------------------------------------------------------------------


async def test_a_replayed_request_writes_one_order_and_queues_one_payment(
    client_factory,
) -> None:
    """The finding: two rows and two payments for one checkout."""
    # Arrange
    pool = UniqueKeyPool()
    redis = FakeRedis()
    client = client_factory(_orders_app(pool, redis))
    headers = {IDEMPOTENCY_HEADER: "checkout-key-1"}

    # Act: the same request twice, as a retried attempt arrives.
    first = await client.post("/orders", json=CHECKOUT, headers=headers)
    second = await client.post("/orders", json=CHECKOUT, headers=headers)

    # Assert: one order, one payment, and the same id both times.
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["order_id"] == second.json()["order_id"]
    assert len(pool.by_key) == 1
    assert len(redis.stream) == 1, redis.stream


async def test_a_replay_is_reported_as_one(client_factory) -> None:
    # Arrange
    client = client_factory(_orders_app(UniqueKeyPool(), FakeRedis()))
    headers = {IDEMPOTENCY_HEADER: "checkout-key-1"}

    # Act
    first = await client.post("/orders", json=CHECKOUT, headers=headers)
    second = await client.post("/orders", json=CHECKOUT, headers=headers)

    # Assert
    assert first.json()["replayed"] is False
    assert second.json()["replayed"] is True


async def test_a_replay_reports_the_stored_payment_status(client_factory) -> None:
    """Not a fresh guess: the first attempt's outcome is what is true."""
    # Arrange: the broker refuses, so the first attempt records `unqueued`.
    pool = UniqueKeyPool()
    client = client_factory(_orders_app(pool, FakeRedis(error=OSError("refused"))))
    headers = {IDEMPOTENCY_HEADER: "checkout-key-1"}

    # Act
    first = await client.post("/orders", json=CHECKOUT, headers=headers)
    second = await client.post("/orders", json=CHECKOUT, headers=headers)

    # Assert
    assert first.json()["payment_status"] == "unqueued"
    assert second.json()["payment_status"] == "unqueued"
    assert second.json()["payment_queued"] is False


async def test_different_keys_are_different_orders(client_factory) -> None:
    # Arrange
    pool = UniqueKeyPool()
    redis = FakeRedis()
    client = client_factory(_orders_app(pool, redis))

    # Act
    first = await client.post(
        "/orders", json=CHECKOUT, headers={IDEMPOTENCY_HEADER: "key-1"}
    )
    second = await client.post(
        "/orders", json=CHECKOUT, headers={IDEMPOTENCY_HEADER: "key-2"}
    )

    # Assert: two orders, two payments -- deduplication must not over-reach.
    assert first.json()["order_id"] != second.json()["order_id"]
    assert len(pool.by_key) == 2
    assert len(redis.stream) == 2


async def test_a_request_without_a_key_is_still_accepted(client_factory) -> None:
    """Direct calls to orders, which the demo's own docs describe, still work."""
    # Arrange
    pool = UniqueKeyPool()
    client = client_factory(_orders_app(pool, FakeRedis()))

    # Act
    first = await client.post("/orders", json=CHECKOUT)
    second = await client.post("/orders", json=CHECKOUT)

    # Assert: no key means no deduplication, so these are two orders.
    assert first.status_code == 201
    assert first.json()["order_id"] != second.json()["order_id"]
    assert len(pool.by_key) == 2
