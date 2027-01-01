"""Turning settings into the real clients each service runs with.

Nothing here connects: the pool opens on first use and the Redis client is
lazy, so a service starts even when its dependencies are faulted.
"""

from __future__ import annotations

from typing import Any

from .clients.http import ResilientHttpClient
from .clients.postgres import OrderRepository, PaymentRepository, StockRepository
from .clients.redis_cache import StockCache
from .clients.redis_stream import PaymentsConsumer, PaymentsPublisher
from .config import ServiceSettings
from .lazy_pool import LazyPool
from .policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_POSTGRES,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
    PAYMENTS_TO_POSTGRES,
)
from .services.gateway import GatewayDeps
from .services.inventory import InventoryDeps
from .services.orders import OrdersDeps
from .services.payments import PaymentsDeps, make_recorder


def _redis(url: str, redis_factory: Any | None = None) -> Any:
    if redis_factory is not None:
        return redis_factory(url)
    from redis.asyncio import Redis  # pragma: no cover - needs the driver

    return Redis.from_url(url, decode_responses=True)  # pragma: no cover


def _pool(dsn: str | None, pool_factory: Any | None = None) -> Any:
    if dsn is None:
        raise ValueError("a Postgres DSN is required for this service")
    return pool_factory(dsn) if pool_factory is not None else LazyPool(dsn)


def build_gateway_deps(settings: ServiceSettings) -> GatewayDeps:
    return GatewayDeps(
        orders=ResilientHttpClient(
            GATEWAY_TO_ORDERS, base_url=settings.orders_base_url or ""
        )
    )


def build_orders_deps(
    settings: ServiceSettings,
    pool_factory: Any | None = None,
    redis_factory: Any | None = None,
) -> OrdersDeps:
    pool = _pool(settings.postgres_dsn, pool_factory)
    redis = _redis(settings.redis_url or "", redis_factory)
    return OrdersDeps(
        inventory=ResilientHttpClient(
            ORDERS_TO_INVENTORY, base_url=settings.inventory_base_url or ""
        ),
        repository=OrderRepository(pool, ORDERS_TO_POSTGRES),
        payments=PaymentsPublisher(redis, ORDERS_TO_PAYMENTS),
    )


def build_inventory_deps(
    settings: ServiceSettings,
    pool_factory: Any | None = None,
    redis_factory: Any | None = None,
) -> InventoryDeps:
    pool = _pool(settings.postgres_dsn, pool_factory)
    redis = _redis(settings.redis_url or "", redis_factory)
    return InventoryDeps(
        cache=StockCache(redis, INVENTORY_TO_REDIS),
        repository=StockRepository(pool, INVENTORY_TO_POSTGRES),
    )


def build_payments_deps(
    settings: ServiceSettings,
    pool_factory: Any | None = None,
    redis_factory: Any | None = None,
) -> PaymentsDeps:
    pool = _pool(settings.postgres_dsn, pool_factory)
    redis = _redis(settings.redis_url or "", redis_factory)
    repository = PaymentRepository(pool, PAYMENTS_TO_POSTGRES)
    return PaymentsDeps(
        consumer=PaymentsConsumer(redis, make_recorder(repository)),
        repository=repository,
    )
