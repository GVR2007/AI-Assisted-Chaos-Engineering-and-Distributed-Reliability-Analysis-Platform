"""Postgres access for the demo services.

Every statement runs through the hop's policy, so the 5s timeout and the
"no retry, no fallback" rule are applied in one place. The repositories take
anything that exposes asyncpg's ``fetchrow`` / ``fetchval`` / ``execute``,
which is what lets the tests drive them with a stub instead of a server.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from ..errors import DependencyUnavailable
from ..execute import call_with_policy
from ..policies import HopPolicy

# The payment status an order carries until its publish has been attempted.
PAYMENT_PENDING = "pending"
#: Statuses an outbox sweep should try again. Kept here, beside the query that
#: reads them, so the two cannot drift apart.
UNSETTLED_PAYMENT_STATUSES: tuple[str, ...] = (PAYMENT_PENDING, "unqueued", "unknown")

# Raised by asyncpg for protocol-level problems; OSError covers the socket.
try:  # pragma: no cover - exercised only where asyncpg is installed
    from asyncpg import PostgresError

    DRIVER_ERRORS: tuple[type[BaseException], ...] = (PostgresError, OSError)
except ImportError:  # pragma: no cover - keeps the module importable bare
    DRIVER_ERRORS = (OSError,)


class PoolLike(Protocol):
    """The slice of ``asyncpg.Pool`` the repositories use."""

    async def fetchrow(self, query: str, *args: Any) -> Any: ...

    async def fetchval(self, query: str, *args: Any) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> Any: ...

    async def execute(self, query: str, *args: Any) -> Any: ...


class PostgresGateway:
    """Runs one statement under a hop policy, translating driver errors."""

    def __init__(self, pool: PoolLike, policy: HopPolicy) -> None:
        self._pool = pool
        self._policy = policy

    @property
    def policy(self) -> HopPolicy:
        return self._policy

    async def run(self, operation: Callable[[PoolLike], Awaitable[Any]]) -> Any:
        async def attempt() -> Any:
            try:
                return await operation(self._pool)
            except DRIVER_ERRORS as exc:
                raise DependencyUnavailable(self._policy.name, str(exc)) from exc

        return await call_with_policy(self._policy, attempt)


class OrderRepository(PostgresGateway):
    """The orders service's own table."""

    async def insert_order(
        self,
        order_id: str,
        sku: str,
        quantity: int,
        amount_cents: int,
        trace_id: str,
        payment_status: str = PAYMENT_PENDING,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Write the order, or return the one this key already wrote.

        The DO UPDATE is a no-op that exists so RETURNING yields a row on
        conflict as well as on insert -- Postgres returns nothing at all from
        DO NOTHING. Comparing the returned order_id with the one passed in is
        how the caller tells a fresh order from a replay (issue #6).
        """
        key = idempotency_key or order_id

        async def operation(pool: PoolLike) -> Any:
            return await pool.fetchrow(
                "INSERT INTO orders"
                " (order_id, sku, quantity, amount_cents, trace_id,"
                " payment_status, idempotency_key)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7)"
                " ON CONFLICT (idempotency_key) DO UPDATE"
                " SET idempotency_key = EXCLUDED.idempotency_key"
                " RETURNING order_id, sku, quantity, amount_cents, trace_id,"
                " payment_status",
                order_id,
                sku,
                quantity,
                amount_cents,
                trace_id,
                payment_status,
                key,
            )

        row = await self.run(operation)
        if row is None:
            # RETURNING always yields a row here: the DO UPDATE sees to the
            # conflict case. Nothing back means the write did not happen, so
            # it is surfaced as a dependency failure, not an empty order.
            raise DependencyUnavailable(
                self._policy.name, "the order insert returned no row"
            )
        return dict(row)

    async def set_payment_status(self, order_id: str, payment_status: str) -> None:
        """Record what became of this order's payment.

        Without this the row said nothing about a payment that never reached
        the broker, so no sweep could ever find it again (issue #12).
        """

        async def operation(pool: PoolLike) -> Any:
            return await pool.execute(
                "UPDATE orders SET payment_status = $2 WHERE order_id = $1",
                order_id,
                payment_status,
            )

        await self.run(operation)

    async def unsettled_orders(self, limit: int) -> list[dict[str, Any]]:
        """Orders whose payment is not known to have been queued."""

        async def operation(pool: PoolLike) -> Any:
            return await pool.fetch(
                "SELECT order_id, amount_cents FROM orders"
                " WHERE payment_status = ANY($1::text[])"
                " ORDER BY created_at LIMIT $2",
                list(UNSETTLED_PAYMENT_STATUSES),
                limit,
            )

        rows = await self.run(operation)
        return [dict(row) for row in rows or []]

    async def fetch_order(self, order_id: str) -> dict[str, Any] | None:
        async def operation(pool: PoolLike) -> Any:
            return await pool.fetchrow(
                "SELECT order_id, sku, quantity, amount_cents, trace_id"
                " FROM orders WHERE order_id = $1",
                order_id,
            )

        row = await self.run(operation)
        return dict(row) if row is not None else None


class StockRepository(PostgresGateway):
    """The inventory service's durable source, and the cache's fallback."""

    async def read_quantity(self, sku: str) -> int | None:
        async def operation(pool: PoolLike) -> Any:
            return await pool.fetchval(
                "SELECT quantity FROM stock WHERE sku = $1", sku
            )

        value = await self.run(operation)
        return None if value is None else int(value)


class PaymentRepository(PostgresGateway):
    """What the payments consumer writes, and what proves it consumed."""

    async def record_payment(
        self, order_id: str, amount_cents: int, status: str, trace_id: str
    ) -> None:
        async def operation(pool: PoolLike) -> Any:
            return await pool.execute(
                "INSERT INTO payments (order_id, amount_cents, status, trace_id)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (order_id) DO NOTHING",
                order_id,
                amount_cents,
                status,
                trace_id,
            )

        await self.run(operation)

    async def fetch_payment(self, order_id: str) -> dict[str, Any] | None:
        async def operation(pool: PoolLike) -> Any:
            return await pool.fetchrow(
                "SELECT order_id, amount_cents, status, trace_id"
                " FROM payments WHERE order_id = $1",
                order_id,
            )

        row = await self.run(operation)
        return dict(row) if row is not None else None
