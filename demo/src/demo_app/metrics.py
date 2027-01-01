"""Hop-level metrics.

Instruments are created lazily so importing a service never depends on a
configured meter provider. Before :func:`demo_app.telemetry.configure_telemetry`
runs, OpenTelemetry hands back no-op instruments and recording is a no-op.
"""

from __future__ import annotations

from functools import cache

from opentelemetry import metrics
# The synchronous gauge is still provisional in the 1.4x API, where it is
# exported as `_Gauge`. `create_gauge` itself is public and returns it.
from opentelemetry.metrics import Counter, Histogram
from opentelemetry.metrics import _Gauge as Gauge

INSTRUMENTATION_NAME = "demo_app.hops"


@cache
def _meter() -> metrics.Meter:
    return metrics.get_meter(INSTRUMENTATION_NAME)


@cache
def hop_attempts() -> Counter:
    """Calls made to a dependency, retries included."""
    return _meter().create_counter(
        "demo_hop_attempts",
        unit="1",
        description="Attempts made against a dependency hop",
    )


@cache
def hop_failures() -> Counter:
    """Attempts that ended in a dependency error."""
    return _meter().create_counter(
        "demo_hop_failures",
        unit="1",
        description="Dependency hop attempts that failed",
    )


@cache
def hop_fallbacks() -> Counter:
    """Times a hop's fallback source answered instead of the primary."""
    return _meter().create_counter(
        "demo_hop_fallbacks",
        unit="1",
        description="Dependency hop calls served by the fallback source",
    )


@cache
def hop_duration() -> Histogram:
    """Wall-clock duration of a dependency hop attempt."""
    return _meter().create_histogram(
        "demo_hop_duration",
        unit="s",
        description="Duration of a dependency hop attempt",
    )


@cache
def payments_pending() -> Gauge:
    """Payment messages delivered to the consumer but not yet acknowledged.

    Design section 7 names consumer lag as this hop's symptom. Without this
    the lag was unobservable: a message could sit pending for ever while
    every reading said zero (issue #10).
    """
    return _meter().create_gauge(
        "demo_payments_pending",
        unit="1",
        description="Payment messages awaiting acknowledgement",
    )


@cache
def payments_reclaimed() -> Counter:
    """Pending payment messages taken back and retried."""
    return _meter().create_counter(
        "demo_payments_reclaimed",
        unit="1",
        description="Pending payment messages redelivered to a consumer",
    )


@cache
def payments_poll_failures() -> Counter:
    """Consecutive failures of the payments poll loop.

    A loop that logs each failure at WARNING and carries on looks identical
    to a quiet service. Counting them lets an alert distinguish a cache that
    came back from one that never did (issue #11).
    """
    return _meter().create_counter(
        "demo_payments_poll_failures",
        unit="1",
        description="Failures of the payments consumer poll loop",
    )
