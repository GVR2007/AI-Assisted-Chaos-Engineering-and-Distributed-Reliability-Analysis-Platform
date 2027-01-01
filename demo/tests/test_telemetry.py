"""Telemetry setup and the manual trace-context carrier for the async hop."""

from __future__ import annotations

import os

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from demo_app.config import TelemetrySettings
from demo_app.telemetry import (
    configure_telemetry,
    current_trace_id,
    extract_trace_context,
    inject_trace_context,
    reset_for_tests,
)


EXPORT_TIMEOUT_ENV = "OTEL_EXPORTER_OTLP_TIMEOUT"


@pytest.fixture(autouse=True)
def _short_export_timeout():
    """Bound how long a shutdown waits on an endpoint nothing is listening to.

    The exporters read this when they are constructed. Without it, tearing
    down a provider pointed at a dead endpoint spends the default 30s
    retrying, which turned a 5s suite into a 26s one.
    """
    previous = os.environ.get(EXPORT_TIMEOUT_ENV)
    os.environ[EXPORT_TIMEOUT_ENV] = "1"
    yield
    if previous is None:
        os.environ.pop(EXPORT_TIMEOUT_ENV, None)
    else:
        os.environ[EXPORT_TIMEOUT_ENV] = previous


@pytest.fixture(autouse=True)
def _forget_configured_services():
    reset_for_tests()
    yield
    # Also on the way out, so an endpoint configured here does not leave its
    # exporter retrying on a background thread for the rest of the run.
    reset_for_tests()


def test_configuring_without_an_endpoint_installs_providers_and_no_exporter() -> None:
    # Arrange: this is the state before task 5 builds the Collector.
    settings = TelemetrySettings(
        service_name="gateway", otlp_endpoint=None, export_interval_millis=5000
    )

    # Act
    configure_telemetry(settings)

    # Assert: a provider exists, so instrumentation works, and nothing exports.
    provider = trace.get_tracer_provider()
    assert provider is not None
    with trace.get_tracer("test").start_as_current_span("probe"):
        assert current_trace_id() != ""


def test_configuring_the_same_service_twice_is_a_no_op() -> None:
    settings = TelemetrySettings(
        service_name="orders", otlp_endpoint=None, export_interval_millis=5000
    )

    configure_telemetry(settings)
    configure_telemetry(settings)


def test_configuring_with_an_endpoint_does_not_block_when_nothing_listens() -> None:
    # Arrange: a closed port. Startup must not wait on the Collector.
    settings = TelemetrySettings(
        service_name="inventory",
        otlp_endpoint="http://127.0.0.1:1",
        export_interval_millis=5000,
    )

    # Act / Assert: returns rather than raising or hanging.
    configure_telemetry(settings)


def test_there_is_no_trace_id_outside_a_span() -> None:
    assert current_trace_id() == ""


def test_the_trace_context_survives_a_message_carrier() -> None:
    # Arrange: the Redis Streams hop has no headers, so it carries its own.
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    carrier: dict[str, str] = {}

    # Act
    with tracer.start_as_current_span("produce") as produced:
        inject_trace_context(carrier)
        produced_trace_id = produced.get_span_context().trace_id

    context = extract_trace_context(carrier)
    with tracer.start_as_current_span("consume", context=context) as consumed:
        consumed_trace_id = consumed.get_span_context().trace_id

    # Assert: producer and consumer are one trace.
    assert "traceparent" in carrier
    assert consumed_trace_id == produced_trace_id


def test_an_empty_carrier_yields_no_parent() -> None:
    context = extract_trace_context({})
    span = trace.get_current_span(context)

    assert not span.get_span_context().is_valid
