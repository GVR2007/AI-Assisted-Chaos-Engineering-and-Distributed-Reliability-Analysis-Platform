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
        self, order_id: str, sku: str, quantity: int, amount_cents: int, trace_id: str
    ) -> None:
        async def operation(pool: PoolLike) -> Any:
            return await pool.execute(
                "INSERT INTO orders (order_id, sku, quantity, amount_cents, trace_id)"
                " VALUES ($1, $2, $3, $4, $5)",
                order_id,
                sku,
                quantity,
                amount_cents,
                trace_id,
            )

        await self.run(operation)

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
