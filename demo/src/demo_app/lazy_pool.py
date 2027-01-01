"""A Postgres pool that connects on first use.

Startup must not block on a dependency: a demo service has to come up and
answer ``/healthz`` even while its database is faulted. So the pool is opened
on the first statement, and a failed open is reported to that one request and
then forgotten, leaving the next request free to try again.
"""

from __future__ import annotations

import asyncio
from typing import Any

MIN_POOL_SIZE = 1
MAX_POOL_SIZE = 10


class LazyPool:
    """Implements :class:`~demo_app.clients.postgres.PoolLike` over asyncpg."""

    def __init__(self, dsn: str, create_pool: Any | None = None) -> None:
        self._dsn = dsn
        self._create_pool = create_pool or _default_create_pool
        self._pool: Any | None = None
        self._lock = asyncio.Lock()

    async def _ensure(self) -> Any:
        if self._pool is not None:
            return self._pool
        async with self._lock:
            if self._pool is None:
                self._pool = await self._create_pool(
                    self._dsn, min_size=MIN_POOL_SIZE, max_size=MAX_POOL_SIZE
                )
        return self._pool

    async def _call(self, method: str, query: str, *args: Any) -> Any:
        pool = await self._ensure()
        try:
            return await getattr(pool, method)(query, *args)
        except OSError:
            # The socket died under us; drop the pool so the next call reopens.
            self._pool = None
            raise

    async def fetchrow(self, query: str, *args: Any) -> Any:
        return await self._call("fetchrow", query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        return await self._call("fetchval", query, *args)

    async def fetch(self, query: str, *args: Any) -> Any:
        return await self._call("fetch", query, *args)

    async def execute(self, query: str, *args: Any) -> Any:
        return await self._call("execute", query, *args)

    async def aclose(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()


async def _default_create_pool(dsn: str, **kwargs: Any) -> Any:  # pragma: no cover
    import asyncpg

    return await asyncpg.create_pool(dsn, **kwargs)
