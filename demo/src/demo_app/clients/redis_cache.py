"""The inventory service's Redis cache.

Section 7 fixes this hop at a 500ms timeout falling back to a Postgres read,
so the cache is allowed to fail: :class:`StockCache` reports failure, and
:mod:`demo_app.services.inventory` decides what to do about it.
"""

from __future__ import annotations

from typing import Any, Protocol

from ..errors import DependencyError, DependencyUnavailable
from ..execute import call_with_policy
from ..policies import HopPolicy

KEY_PREFIX = "demo:stock:"
CACHE_TTL_SECONDS = 60


class RedisLike(Protocol):
    """The slice of ``redis.asyncio.Redis`` the cache uses."""

    async def get(self, name: str) -> Any: ...

    async def set(self, name: str, value: Any, ex: int | None = None) -> Any: ...


def cache_key(sku: str) -> str:
    return f"{KEY_PREFIX}{sku}"


class StockCache:
    """Reads and writes stock quantities under the Redis hop policy."""

    def __init__(self, redis: RedisLike, policy: HopPolicy) -> None:
        self._redis = redis
        self._policy = policy

    @property
    def policy(self) -> HopPolicy:
        return self._policy

    async def read_quantity(self, sku: str) -> int | None:
        """Return the cached quantity, or ``None`` on a clean miss.

        Raises :class:`~demo_app.errors.DependencyError` when Redis itself is
        the problem, which is the signal the fallback reacts to. A miss is not
        a failure and must not look like one.
        """

        async def attempt() -> int | None:
            try:
                raw = await self._redis.get(cache_key(sku))
            except Exception as exc:  # noqa: BLE001 - driver errors vary by client
                raise DependencyUnavailable(self._policy.name, str(exc)) from exc
            return _as_quantity(raw)

        return await call_with_policy(self._policy, attempt)

    async def write_quantity(self, sku: str, quantity: int) -> bool:
        """Populate the cache. Returns whether the write landed.

        A failed backfill is logged by the caller and never fails the request:
        the answer has already been produced from Postgres.
        """
        try:
            await call_with_policy(self._policy, self._writer(sku, quantity))
        except DependencyError:
            return False
        return True

    def _writer(self, sku: str, quantity: int) -> Any:
        async def attempt() -> None:
            try:
                await self._redis.set(
                    cache_key(sku), str(quantity), ex=CACHE_TTL_SECONDS
                )
            except Exception as exc:  # noqa: BLE001 - driver errors vary by client
                raise DependencyUnavailable(self._policy.name, str(exc)) from exc

        return attempt


def _as_quantity(raw: Any) -> int | None:
    """Decode a cached value, treating anything unreadable as a miss."""
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode(errors="replace")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None
