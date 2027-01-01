"""Every pool the repositories are given must implement the whole protocol.

`unsettled_orders` (issue #12) calls `fetch`, which FakePool had and LazyPool
did not -- so the outbox sweep would have raised AttributeError on the real
pool every time. The sweep catches broad exceptions to outlive its
dependencies, so it would have logged "outbox sweep failed, retrying" for
ever while recovering nothing: the exact silent failure the issue is about.

A structural check, so adding a method to PoolLike cannot leave the real
implementation behind again.
"""

from __future__ import annotations

import inspect

import pytest

from demo_app.clients.postgres import PoolLike
from demo_app.clients.redis_stream import StreamRedisLike
from demo_app.lazy_pool import LazyPool

PROTOCOL_METHODS = sorted(
    name
    for name in PoolLike.__protocol_attrs__
    if not name.startswith("_")
)


def test_the_protocol_is_not_empty() -> None:
    """Guards the guard: an empty list would make the next test vacuous."""
    assert PROTOCOL_METHODS, PoolLike.__protocol_attrs__


@pytest.mark.parametrize("method", PROTOCOL_METHODS)
def test_lazy_pool_implements_every_pool_method(method: str) -> None:
    # Assert
    implementation = getattr(LazyPool, method, None)
    assert implementation is not None, f"LazyPool is missing {method}()"
    assert inspect.iscoroutinefunction(implementation), method


@pytest.mark.parametrize("method", PROTOCOL_METHODS)
def test_each_pool_method_takes_a_query_and_arguments(method: str) -> None:
    """The repositories call every one of these as (query, *args)."""
    # Arrange
    signature = inspect.signature(getattr(LazyPool, method))

    # Assert
    parameters = list(signature.parameters)
    assert parameters[:2] == ["self", "query"], parameters


# --------------------------------------------------------------------------
# The same guard for the stream client, which grew two methods for issue #10.
# --------------------------------------------------------------------------

STREAM_METHODS = sorted(
    name
    for name in StreamRedisLike.__protocol_attrs__
    if not name.startswith("_")
)


def test_the_stream_protocol_is_not_empty() -> None:
    assert STREAM_METHODS, StreamRedisLike.__protocol_attrs__


@pytest.mark.parametrize("method", STREAM_METHODS)
def test_the_real_redis_client_implements_every_stream_method(method: str) -> None:
    """xautoclaim and xpending were added to the protocol by issue #10's fix."""
    # Arrange
    from redis.asyncio import Redis

    # Assert
    assert hasattr(Redis, method), f"redis.asyncio.Redis is missing {method}()"


@pytest.mark.parametrize("method", ["xautoclaim", "xpending"])
def test_the_added_stream_methods_are_called_with_the_real_signature(
    method: str,
) -> None:
    """The fake cannot vouch for the driver, so the driver is checked."""
    # Arrange
    from redis.asyncio import Redis

    declared = inspect.signature(getattr(StreamRedisLike, method))
    real = inspect.signature(getattr(Redis, method))

    # Assert: every parameter this package passes exists on the real client.
    for name in declared.parameters:
        if name == "self":
            continue
        assert name in real.parameters, f"{method}() has no {name} parameter"
