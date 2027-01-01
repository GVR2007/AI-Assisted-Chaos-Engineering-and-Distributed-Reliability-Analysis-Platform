"""The inventory service: the deliberate contrast case.

Section 7 fixes ``inventory -> Redis`` at a 500ms timeout **falling back to a
Postgres read**. The user path degrades rather than breaking, which is what
lets the analysis engine tell a failed dependency from a failed service.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException

from .. import metrics
from ..clients.postgres import StockRepository
from ..clients.redis_cache import StockCache
from ..errors import DependencyError
from ..policies import INVENTORY_TO_POSTGRES, INVENTORY_TO_REDIS
from ..telemetry import current_trace_id
from .common import add_identity_routes, as_http_error

SERVICE_NAME = "inventory"
NOT_FOUND = 404

SOURCE_CACHE = "redis"
SOURCE_FALLBACK = "postgres-fallback"
SOURCE_BACKFILL = "postgres-backfill"

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InventoryDeps:
    """The cache and the durable source behind it."""

    cache: StockCache
    repository: StockRepository


@dataclass(frozen=True, slots=True)
class StockReading:
    quantity: int | None
    source: str


def create_app(deps: InventoryDeps) -> FastAPI:
    """Build the inventory application around its dependencies."""
    app = FastAPI(title="demo-inventory", version="0.1.0")
    add_identity_routes(app, SERVICE_NAME)

    @app.get("/stock/{sku}")
    async def read_stock(sku: str) -> dict[str, Any]:
        reading = await _read(deps, sku)
        if reading.quantity is None:
            raise HTTPException(status_code=NOT_FOUND, detail="unknown sku")
        return {
            "sku": sku,
            "quantity": reading.quantity,
            "source": reading.source,
            "trace_id": current_trace_id(),
        }

    return app


async def _read(deps: InventoryDeps, sku: str) -> StockReading:
    """Read the cache, falling back to Postgres when Redis fails."""
    try:
        cached = await deps.cache.read_quantity(sku)
    except DependencyError as exc:
        logger.warning("redis hop failed, falling back to postgres: %s", exc.detail)
        metrics.hop_fallbacks().add(1, {"hop": INVENTORY_TO_REDIS.name})
        return await _from_postgres(deps, sku, SOURCE_FALLBACK, backfill=False)
    if cached is not None:
        return StockReading(quantity=cached, source=SOURCE_CACHE)
    # A clean miss is not a failure, so it is not counted as a fallback.
    return await _from_postgres(deps, sku, SOURCE_BACKFILL, backfill=True)


async def _from_postgres(
    deps: InventoryDeps, sku: str, source: str, *, backfill: bool
) -> StockReading:
    try:
        quantity = await deps.repository.read_quantity(sku)
    except DependencyError as exc:
        # Both the cache and its fallback are gone: there is no answer left.
        raise as_http_error(exc, INVENTORY_TO_POSTGRES) from exc
    if backfill and quantity is not None and not await deps.cache.write_quantity(
        sku, quantity
    ):
        logger.info("cache backfill for %s did not land", sku)
    return StockReading(quantity=quantity, source=source)
