"""The pool opens on first use, so a faulted database cannot block startup."""

from __future__ import annotations

from typing import Any

import pytest

from demo_app.lazy_pool import LazyPool
from fakes import FakePool


def _factory(pool: Any, opens: list[str]) -> Any:
    async def create_pool(dsn: str, **_: Any) -> Any:
        opens.append(dsn)
        return pool

    return create_pool


async def test_constructing_the_pool_connects_to_nothing() -> None:
    # Arrange / Act
    opens: list[str] = []
    LazyPool("postgresql://demo_app_user@demo-postgres/demo_app", _factory(None, opens))

    # Assert
    assert opens == []


async def test_the_first_statement_opens_the_pool_once() -> None:
    opens: list[str] = []
    inner = FakePool(row={"order_id": "abc"}, value=3)
    pool = LazyPool("postgresql://demo/db", _factory(inner, opens))

    assert await pool.fetchrow("SELECT 1") == {"order_id": "abc"}
    assert await pool.fetchval("SELECT 2") == 3
    assert await pool.execute("SELECT 3") == "OK"
    assert len(opens) == 1


async def test_a_failed_open_is_reported_and_then_retried() -> None:
    # Arrange
    attempts = 0

    async def create_pool(dsn: str, **_: Any) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("connection refused")
        return FakePool(value=1)

    pool = LazyPool("postgresql://demo/db", create_pool)

    # Act / Assert: the first request sees the failure, the next one succeeds.
    with pytest.raises(OSError, match="connection refused"):
        await pool.fetchval("SELECT 1")
    assert await pool.fetchval("SELECT 1") == 1
    assert attempts == 2


async def test_a_broken_socket_drops_the_pool_so_the_next_call_reopens() -> None:
    opens: list[str] = []
    pool = LazyPool(
        "postgresql://demo/db", _factory(FakePool(error=OSError("reset")), opens)
    )

    with pytest.raises(OSError, match="reset"):
        await pool.execute("SELECT 1")
    with pytest.raises(OSError, match="reset"):
        await pool.execute("SELECT 1")

    assert len(opens) == 2


async def test_closing_an_opened_pool_closes_the_driver_pool() -> None:
    # Arrange
    closed = False

    class Closeable(FakePool):
        async def close(self) -> None:
            nonlocal closed
            closed = True

    pool = LazyPool("postgresql://demo/db", _factory(Closeable(value=1), []))
    await pool.fetchval("SELECT 1")

    # Act
    await pool.aclose()

    # Assert
    assert closed is True


async def test_closing_an_unopened_pool_is_harmless() -> None:
    await LazyPool("postgresql://demo/db", _factory(None, [])).aclose()
