"""inventory -> Redis: 500ms, then the Postgres fallback takes over.

This is the contrast case. The user path has to degrade, not break, which is
what lets the analysis engine tell a failed dependency from a failed service.
"""

from __future__ import annotations

from demo_app.clients.postgres import StockRepository
from demo_app.clients.redis_cache import StockCache, cache_key
from demo_app.policies import INVENTORY_TO_POSTGRES, INVENTORY_TO_REDIS
from demo_app.services.inventory import (
    SOURCE_BACKFILL,
    SOURCE_CACHE,
    SOURCE_FALLBACK,
    InventoryDeps,
    create_app,
)
from fakes import FakePool, FakeRedis

SKU = "demo-widget"


def _deps(redis: FakeRedis, pool: FakePool) -> InventoryDeps:
    return InventoryDeps(
        cache=StockCache(redis, INVENTORY_TO_REDIS),
        repository=StockRepository(pool, INVENTORY_TO_POSTGRES),
    )


async def test_a_cache_hit_is_answered_from_redis(client_factory) -> None:
    # Arrange
    redis = FakeRedis(values={cache_key(SKU): "42"})
    pool = FakePool(value=7)

    # Act
    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    # Assert: Postgres is not touched on the happy path.
    assert response.json()["quantity"] == 42
    assert response.json()["source"] == SOURCE_CACHE
    assert pool.calls == []


async def test_a_redis_outage_falls_back_to_postgres_and_still_answers_200(
    client_factory,
) -> None:
    # Arrange
    redis = FakeRedis(error=ConnectionError("redis down"))
    pool = FakePool(value=42)

    # Act
    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    # Assert: degraded, not broken.
    assert response.status_code == 200
    assert response.json()["quantity"] == 42
    assert response.json()["source"] == SOURCE_FALLBACK
    assert [call[0] for call in pool.calls] == ["fetchval"]


async def test_a_redis_timeout_past_500ms_falls_back_to_postgres(
    client_factory,
) -> None:
    # Arrange: slower than the 500ms this hop allows.
    redis = FakeRedis(values={cache_key(SKU): "42"}, delay=0.8)
    pool = FakePool(value=9)

    # Act
    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    # Assert
    assert response.status_code == 200
    assert response.json()["quantity"] == 9
    assert response.json()["source"] == SOURCE_FALLBACK


async def test_a_clean_miss_reads_postgres_and_backfills_the_cache(
    client_factory,
) -> None:
    # Arrange: an empty but healthy cache is a miss, not a failure.
    redis = FakeRedis()
    pool = FakePool(value=11)

    # Act
    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    # Assert
    assert response.json()["source"] == SOURCE_BACKFILL
    assert redis.values[cache_key(SKU)] == "11"


async def test_a_corrupt_cache_value_is_treated_as_a_miss(client_factory) -> None:
    redis = FakeRedis(values={cache_key(SKU): "not-a-number"})
    pool = FakePool(value=3)

    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    assert response.json()["quantity"] == 3
    assert response.json()["source"] == SOURCE_BACKFILL


async def test_losing_redis_and_postgres_together_is_a_503(client_factory) -> None:
    redis = FakeRedis(error=ConnectionError("redis down"))
    pool = FakePool(error=OSError("postgres down"))

    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    assert response.status_code == 503


async def test_an_unknown_sku_is_404(client_factory) -> None:
    redis = FakeRedis()
    pool = FakePool(value=None)

    response = await client_factory(create_app(_deps(redis, pool))).get("/stock/nope")

    assert response.status_code == 404


async def test_a_failed_backfill_does_not_spoil_the_answer(client_factory) -> None:
    # Arrange: reads succeed, the write back into the cache does not.
    class WriteOnlyFailure(FakeRedis):
        async def set(self, name: str, value: object, ex: int | None = None) -> object:
            raise ConnectionError("read-only replica")

    redis = WriteOnlyFailure()
    pool = FakePool(value=5)

    response = await client_factory(create_app(_deps(redis, pool))).get(f"/stock/{SKU}")

    assert response.status_code == 200
    assert response.json()["quantity"] == 5


async def test_the_cache_reports_a_failed_write_without_raising() -> None:
    redis = FakeRedis(error=ConnectionError("down"))
    cache = StockCache(redis, INVENTORY_TO_REDIS)

    assert await cache.write_quantity(SKU, 1) is False


async def test_the_cache_reports_a_successful_write() -> None:
    redis = FakeRedis()
    cache = StockCache(redis, INVENTORY_TO_REDIS)

    assert await cache.write_quantity(SKU, 4) is True
    assert redis.values[cache_key(SKU)] == "4"


async def test_a_byte_string_from_a_non_decoding_client_is_read() -> None:
    # Arrange: a Redis client without decode_responses hands back bytes.
    redis = FakeRedis(values={cache_key(SKU): b"23"})  # type: ignore[dict-item]
    cache = StockCache(redis, INVENTORY_TO_REDIS)

    # Act / Assert
    assert await cache.read_quantity(SKU) == 23


def test_the_cache_exposes_the_policy_it_enforces() -> None:
    assert StockCache(FakeRedis(), INVENTORY_TO_REDIS).policy is INVENTORY_TO_REDIS
