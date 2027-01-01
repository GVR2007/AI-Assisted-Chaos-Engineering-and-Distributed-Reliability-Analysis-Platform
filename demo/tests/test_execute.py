"""The hop executor applies what the policy declares.

A policy that says "1 retry at 200ms" is only worth asserting if the code that
reads it makes exactly two calls and waits exactly 200ms between them.
"""

from __future__ import annotations

import asyncio

import pytest

from demo_app.errors import DependencyTimeout, DependencyUnavailable, Overloaded
from demo_app.execute import ConcurrencyGate, call_with_policy
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_REDIS,
    ORDERS_TO_POSTGRES,
    FailureMode,
    HopPolicy,
)
from fakes import CallRecorder, SleepRecorder


async def test_a_healthy_hop_is_called_once_and_never_waits() -> None:
    # Arrange
    operation = CallRecorder(result={"ok": True})
    sleeper = SleepRecorder()

    # Act
    result = await call_with_policy(GATEWAY_TO_ORDERS, operation, sleep=sleeper)

    # Assert
    assert result == {"ok": True}
    assert operation.attempts == 1
    assert sleeper.waits == []


async def test_gateway_to_orders_retries_exactly_once_at_200ms() -> None:
    # Arrange: fail the first call only.
    operation = CallRecorder(
        failures=1, error=DependencyUnavailable("gateway->orders", "boom")
    )
    sleeper = SleepRecorder()

    # Act
    result = await call_with_policy(GATEWAY_TO_ORDERS, operation, sleep=sleeper)

    # Assert
    assert result == "ok"
    assert operation.attempts == 2
    assert sleeper.waits == [0.2]


async def test_the_retry_budget_is_spent_and_then_the_error_surfaces() -> None:
    operation = CallRecorder(
        failures=99, error=DependencyUnavailable("gateway->orders", "boom")
    )
    sleeper = SleepRecorder()

    with pytest.raises(DependencyUnavailable):
        await call_with_policy(GATEWAY_TO_ORDERS, operation, sleep=sleeper)

    # Two attempts, one wait: no hidden third try.
    assert operation.attempts == 2
    assert sleeper.waits == [0.2]


async def test_a_hop_without_retries_is_called_once(
) -> None:
    operation = CallRecorder(
        failures=99, error=DependencyUnavailable("orders->postgres", "down")
    )
    sleeper = SleepRecorder()

    with pytest.raises(DependencyUnavailable):
        await call_with_policy(ORDERS_TO_POSTGRES, operation, sleep=sleeper)

    assert operation.attempts == 1
    assert sleeper.waits == []


async def test_overrunning_the_timeout_raises_a_timeout_and_cancels_the_call() -> None:
    # Arrange: the Redis hop allows 500ms; this operation wants far longer.
    slow = CallRecorder(delay=5.0)

    # Act / Assert
    with pytest.raises(DependencyTimeout, match="exceeded 0.5s timeout"):
        await call_with_policy(INVENTORY_TO_REDIS, slow)


async def test_a_non_dependency_error_is_not_retried() -> None:
    # A rejected order is an answer, not an outage.
    operation = CallRecorder(failures=99, error=ValueError("rejected"))
    sleeper = SleepRecorder()

    with pytest.raises(ValueError, match="rejected"):
        await call_with_policy(GATEWAY_TO_ORDERS, operation, sleep=sleeper)

    assert operation.attempts == 1
    assert sleeper.waits == []


def test_the_gate_reflects_the_policy_limit() -> None:
    assert ConcurrencyGate(GATEWAY_TO_ORDERS).limit == 50
    assert ConcurrencyGate(ORDERS_TO_POSTGRES).limit is None


async def test_the_concurrency_limit_caps_calls_in_flight() -> None:
    # Arrange: a 3-slot hop and a barrier that holds every call open.
    policy = HopPolicy(
        name="test->peer",
        timeout_seconds=5.0,
        retries=0,
        failure_mode=FailureMode.PROPAGATE,
        concurrency_limit=3,
    )
    gate = ConcurrencyGate(policy)
    in_flight = 0
    peak = 0
    release = asyncio.Event()

    async def operation() -> None:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await release.wait()
        in_flight -= 1

    # Act
    tasks = [
        asyncio.create_task(call_with_policy(policy, operation, gate=gate))
        for _ in range(10)
    ]
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(*tasks)

    # Assert
    assert peak == 3


async def test_a_full_gate_sheds_instead_of_queueing_forever() -> None:
    # Arrange: one slot, already taken, and a hop that waits only 50ms for it.
    policy = HopPolicy(
        name="test->peer",
        timeout_seconds=0.05,
        retries=0,
        failure_mode=FailureMode.PROPAGATE,
        concurrency_limit=1,
    )
    gate = ConcurrencyGate(policy)
    operation = CallRecorder()

    # Act / Assert
    async with gate.hold():
        with pytest.raises(Overloaded, match="concurrency limit of 1 full"):
            await call_with_policy(policy, operation, gate=gate)

    # The shed call never reached the peer.
    assert operation.attempts == 0


async def test_a_limitless_gate_never_blocks() -> None:
    gate = ConcurrencyGate(ORDERS_TO_POSTGRES)
    async with gate.hold():
        assert gate.limit is None
