"""Stubs that stand in for Postgres, Redis and peer services.

They exist so the resilience assertions run without Docker: every test that
asserts a timeout, a retry count, a backoff or a fallback drives one of these.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any


class FakePool:
    """A :class:`~demo_app.clients.postgres.PoolLike` with scripted answers."""

    def __init__(
        self,
        *,
        row: Any = None,
        value: Any = None,
        error: BaseException | None = None,
        delay: float = 0.0,
    ) -> None:
        self.row = row
        self.value = value
        self.error = error
        self.delay = delay
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []

    async def _answer(self, method: str, query: str, args: tuple[Any, ...]) -> Any:
        self.calls.append((method, query, args))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return {"fetchrow": self.row, "fetchval": self.value}.get(method, "OK")

    async def fetchrow(self, query: str, *args: Any) -> Any:
        return await self._answer("fetchrow", query, args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        return await self._answer("fetchval", query, args)

    async def execute(self, query: str, *args: Any) -> Any:
        return await self._answer("execute", query, args)


@dataclass
class FakeRedis:
    """Enough of ``redis.asyncio.Redis`` for the cache and the stream hop."""

    values: dict[str, str] = field(default_factory=dict)
    error: BaseException | None = None
    delay: float = 0.0
    stream: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    acked: list[str] = field(default_factory=list)
    groups: list[tuple[str, str]] = field(default_factory=list)
    group_error: BaseException | None = None
    reads: list[tuple[str, str]] = field(default_factory=list)
    _next_id: int = 0

    async def _gate(self) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error

    async def get(self, name: str) -> Any:
        await self._gate()
        return self.values.get(name)

    async def set(self, name: str, value: Any, ex: int | None = None) -> Any:
        await self._gate()
        self.values[name] = value
        return True

    async def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> Any:
        await self._gate()
        self._next_id += 1
        message_id = f"{self._next_id}-0"
        self.stream.append((message_id, dict(fields)))
        return message_id

    async def xgroup_create(
        self, name: str, groupname: str, id: str = "$", mkstream: bool = False
    ) -> Any:
        if self.group_error is not None:
            raise self.group_error
        self.groups.append((name, groupname))
        return True

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> Any:
        await self._gate()
        self.reads.append((groupname, consumername))
        if not self.stream:
            # A real XREADGROUP blocks for `block` ms on an empty stream. The
            # fake has to yield too, or a polling loop never lets go of the
            # event loop.
            await asyncio.sleep(min((block or 0) / 1000, 0.01))
            return []
        batch, self.stream = self.stream, []
        return [(next(iter(streams)), batch)]

    async def xack(self, name: str, groupname: str, *ids: Any) -> Any:
        self.acked.extend(str(one) for one in ids)
        return len(ids)


class CallRecorder:
    """An async operation that records attempts and fails a set number of times."""

    def __init__(
        self,
        *,
        failures: int = 0,
        error: BaseException | None = None,
        result: Any = "ok",
        delay: float = 0.0,
    ) -> None:
        self.failures = failures
        self.error = error
        self.result = result
        self.delay = delay
        self.attempts = 0

    async def __call__(self) -> Any:
        self.attempts += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.attempts <= self.failures and self.error is not None:
            raise self.error
        return self.result


class SleepRecorder:
    """Replaces ``asyncio.sleep`` so backoffs are asserted, not waited out."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
