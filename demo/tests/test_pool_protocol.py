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
