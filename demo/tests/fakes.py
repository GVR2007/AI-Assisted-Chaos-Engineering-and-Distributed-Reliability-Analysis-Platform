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
        rows: list[Any] | None = None,
        value: Any = None,
        error: BaseException | None = None,
        delay: float = 0.0,
    ) -> None:
        self.row = row
        self.rows = [] if rows is None else rows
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
        if method == "fetchrow" and self.row is None and "RETURNING" in query:
            # A real server echoes the row an INSERT ... RETURNING wrote. A
            # fake that answered None here would make the caller look broken
            # when it is the fixture that is incomplete.
            return _returned_row(query, args)
        return {
            "fetchrow": self.row,
            "fetchval": self.value,
            "fetch": self.rows,
        }.get(method, "OK")

    async def fetchrow(self, query: str, *args: Any) -> Any:
        return await self._answer("fetchrow", query, args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        return await self._answer("fetchval", query, args)

    async def fetch(self, query: str, *args: Any) -> Any:
        return await self._answer("fetch", query, args)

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
    # Entries delivered to the group and not yet acknowledged. A real stream
    # keeps these in the Pending Entries List, where they stay until they are
    # acked or claimed -- which is the behaviour issue #10 is about.
    delivered: dict[str, dict[str, str]] = field(default_factory=dict)
    claims: list[str] = field(default_factory=list)
    # A real cache with no persistence loses its consumer groups on restart,
    # after which every read fails with NOGROUP until something recreates it
    # (issue #11). `group_exists` models that: set it False to simulate a
    # restart, and xgroup_create sets it back.
    group_exists: bool = True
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
        self.group_exists = True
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
        if not self.group_exists:
            raise RuntimeError(
                f"NOGROUP No such consumer group '{groupname}' for key name"
                f" '{next(iter(streams))}'"
            )
        if not self.stream:
            # A real XREADGROUP blocks for `block` ms on an empty stream. The
            # fake has to yield too, or a polling loop never lets go of the
            # event loop.
            await asyncio.sleep(min((block or 0) / 1000, 0.01))
            return []
        batch, self.stream = self.stream, []
        # Delivered, not yet acknowledged: it is pending from here on.
        for message_id, fields in batch:
            self.delivered[_text(message_id)] = fields
        return [(next(iter(streams)), batch)]

    async def xack(self, name: str, groupname: str, *ids: Any) -> Any:
        self.acked.extend(str(one) for one in ids)
        for one in ids:
            self.delivered.pop(_text(one), None)
        return len(ids)

    async def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str = "0-0",
        count: int | None = None,
        justid: bool = False,
    ) -> Any:
        """Hand back the pending entries, as a real XAUTOCLAIM would."""
        await self._gate()
        self.claims.append(consumername)
        taken = list(self.delivered.items())[: count or len(self.delivered)]
        return ("0-0", taken, [])

    async def xpending(self, name: str, groupname: str) -> Any:
        await self._gate()
        return {"pending": len(self.delivered)}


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


#: Column order of the orders INSERT, so the fake can echo what it wrote.
ORDERS_INSERT_COLUMNS = (
    "order_id",
    "sku",
    "quantity",
    "amount_cents",
    "trace_id",
    "payment_status",
    "idempotency_key",
)


def _returned_row(query: str, args: tuple[Any, ...]) -> dict[str, Any]:
    """Build the row an ``INSERT ... RETURNING`` would hand back."""
    if "INSERT INTO orders" not in query:
        return {}
    return dict(zip(ORDERS_INSERT_COLUMNS, args, strict=False))


def _text(value: Any) -> str:
    """Message ids arrive as bytes from a real driver and str from this fake."""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)
