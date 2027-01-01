"""Executing one dependency hop under its :class:`~demo_app.policies.HopPolicy`.

Every synchronous hop in the demo goes through :func:`call_with_policy`, so the
timeout, retry count, backoff and concurrency limit a hop advertises are the
ones it actually applies. The tests drive this module with stub operations, so
they assert the configured behaviour without a running stack.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TypeVar

from opentelemetry import trace

from . import metrics
from .errors import DependencyError, DependencyTimeout, Overloaded
from .policies import HopPolicy

T = TypeVar("T")

Operation = Callable[[], Awaitable[T]]
Sleeper = Callable[[float], Awaitable[None]]

_tracer = trace.get_tracer("demo_app.execute")


class ConcurrencyGate:
    """Bounds the calls in flight on one hop.

    Waiting is bounded by the hop's own timeout, so a saturated gate sheds with
    :class:`~demo_app.errors.Overloaded` instead of growing an unbounded queue.
    A policy without a limit gets a gate that never blocks.
    """

    def __init__(self, policy: HopPolicy) -> None:
        self._policy = policy
        self._limit = policy.concurrency_limit
        self._semaphore = (
            asyncio.Semaphore(self._limit) if self._limit is not None else None
        )

    @property
    def limit(self) -> int | None:
        return self._limit

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        if self._semaphore is None:
            yield
            return
        try:
            await asyncio.wait_for(
                self._semaphore.acquire(), self._policy.timeout_seconds
            )
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise Overloaded(
                self._policy.name,
                f"concurrency limit of {self._limit} full",
            ) from exc
        try:
            yield
        finally:
            self._semaphore.release()


async def call_with_policy(
    policy: HopPolicy,
    operation: Operation[T],
    *,
    gate: ConcurrencyGate | None = None,
    sleep: Sleeper = asyncio.sleep,
) -> T:
    """Run ``operation`` under ``policy`` and return its result.

    Raises :class:`~demo_app.errors.DependencyError` once the policy's attempts
    are spent. Exceptions that are not dependency errors are not retried: a
    rejected order is an answer, not an outage.
    """
    gate = gate if gate is not None else ConcurrencyGate(policy)
    async with gate.hold():
        return await _attempt_until_spent(policy, operation, sleep)


async def _attempt_until_spent(
    policy: HopPolicy, operation: Operation[T], sleep: Sleeper
) -> T:
    last_error: DependencyError | None = None
    for attempt in range(1, policy.attempts + 1):
        try:
            return await _single_attempt(policy, operation, attempt)
        except DependencyError as exc:
            last_error = exc
            if attempt < policy.attempts:
                await sleep(policy.backoff_seconds or 0.0)
    assert last_error is not None  # noqa: S101 - the loop always runs once
    raise last_error


async def _single_attempt(
    policy: HopPolicy, operation: Operation[T], attempt: int
) -> T:
    attributes = {"hop": policy.name, "attempt": attempt}
    started = time.monotonic()
    with _tracer.start_as_current_span(policy.name) as span:
        span.set_attribute("demo.hop", policy.name)
        span.set_attribute("demo.hop.attempt", attempt)
        span.set_attribute("demo.hop.timeout_seconds", policy.timeout_seconds)
        metrics.hop_attempts().add(1, attributes)
        try:
            result = await asyncio.wait_for(operation(), policy.timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise _record_failure(
                span,
                attributes,
                DependencyTimeout(
                    policy.name, f"exceeded {policy.timeout_seconds}s timeout"
                ),
            ) from exc
        except DependencyError as exc:
            raise _record_failure(span, attributes, exc) from None
        finally:
            metrics.hop_duration().record(time.monotonic() - started, attributes)
        return result


def _record_failure(
    span: trace.Span, attributes: dict[str, object], error: DependencyError
) -> DependencyError:
    span.set_status(trace.Status(trace.StatusCode.ERROR, error.detail))
    span.set_attribute("demo.hop.outcome", type(error).__name__)
    metrics.hop_failures().add(1, {**attributes, "error": type(error).__name__})
    return error
