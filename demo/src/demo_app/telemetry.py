"""OpenTelemetry setup for the demo services: traces, metrics and logs.

Export is OTLP over HTTP to an endpoint given by ``OTEL_EXPORTER_OTLP_ENDPOINT``.
Task 5 builds the Collector; until then the variable is simply unset, which
turns every exporter off rather than leaving the services retrying. Even when
the variable is set, nothing here blocks startup: the batch processors hand
work to background threads and a refused connection is logged, not raised.
"""

from __future__ import annotations

import logging
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import set_logger_provider
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span

from .config import OTLP_ENDPOINT_ENV, TelemetrySettings
from .otel_logging import OTelLoggingHandler, StderrHandler
from .peer_attribution import PeerAttributionProcessor
from .topology import proxy_endpoints

# Named so a reconfiguration replaces it instead of stacking a duplicate.
CONSOLE_HANDLER_NAME = "demo-console"
CONSOLE_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

TRACES_PATH = "/v1/traces"
METRICS_PATH = "/v1/metrics"
LOGS_PATH = "/v1/logs"

_configured: set[str] = set()
# Providers this module created, so a test can shut their background
# exporter threads down instead of leaving them retrying after the run.
_providers: list[Any] = []
_logger = logging.getLogger(__name__)


def _resource(settings: TelemetrySettings) -> Resource:
    return Resource.create(
        {
            "service.name": settings.service_name,
            "service.namespace": "chaos-demo",
        }
    )


def _install_tracing(settings: TelemetrySettings, resource: Resource) -> None:
    provider = TracerProvider(resource=resource)
    _providers.append(provider)
    # Before the exporter, so nothing leaves the process still attributing a
    # hop to the proxy that carried it. Adding it unconditionally keeps the
    # proxied and unproxied paths one path: with no proxy configured the
    # endpoint map is empty and the processor is a no-op.
    provider.add_span_processor(PeerAttributionProcessor(proxy_endpoints()))
    if settings.otlp_endpoint:
        exporter = OTLPSpanExporter(endpoint=settings.otlp_endpoint + TRACES_PATH)
        provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)


def _install_metrics(settings: TelemetrySettings, resource: Resource) -> None:
    readers = []
    if settings.otlp_endpoint:
        exporter = OTLPMetricExporter(endpoint=settings.otlp_endpoint + METRICS_PATH)
        readers.append(
            PeriodicExportingMetricReader(
                exporter, export_interval_millis=settings.export_interval_millis
            )
        )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=readers))


def _install_console_logging(settings: TelemetrySettings) -> None:
    """Give the root logger a stderr handler, whatever OTLP is doing.

    Without this the OTel handler is the only root handler once an endpoint
    is set, which disables Python's last-resort stderr output -- so the
    exporter's own "Failed to export" errors are written into the pipeline
    that is failing, and a dead Collector is indistinguishable from a healthy
    quiet service. The root level comes from configuration too, because the
    default WARNING drops every ``logger.info`` in this package.
    """
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    for handler in root.handlers:
        if getattr(handler, "name", None) == CONSOLE_HANDLER_NAME:
            handler.setLevel(settings.log_level)
            return
    handler = StderrHandler()
    handler.name = CONSOLE_HANDLER_NAME
    handler.setLevel(settings.log_level)
    handler.setFormatter(logging.Formatter(CONSOLE_FORMAT))
    root.addHandler(handler)


def _install_logging(settings: TelemetrySettings, resource: Resource) -> None:
    provider = LoggerProvider(resource=resource)
    _providers.append(provider)
    set_logger_provider(provider)
    if not settings.otlp_endpoint:
        return
    exporter = OTLPLogExporter(endpoint=settings.otlp_endpoint + LOGS_PATH)
    provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
    logging.getLogger().addHandler(
        OTelLoggingHandler(provider, level=logging.getLevelNamesMapping()[settings.log_level])
    )


def configure_telemetry(settings: TelemetrySettings) -> None:
    """Install tracer, meter and logger providers for one service.

    Calling it twice for the same service is a no-op, so importing a service
    module from a test does not fight the global providers.
    """
    if settings.service_name in _configured:
        return
    _configured.add(settings.service_name)
    resource = _resource(settings)
    # Console logging first, so anything the exporters say on the way up is
    # visible rather than swallowed by the pipeline being set up.
    _install_console_logging(settings)
    _install_tracing(settings, resource)
    _install_metrics(settings, resource)
    _install_logging(settings, resource)
    if settings.otlp_endpoint:
        _logger.info(
            "%s: telemetry export enabled to %s",
            settings.service_name,
            settings.otlp_endpoint,
        )
    else:
        _logger.info(
            "%s: telemetry export disabled, %s is unset",
            settings.service_name,
            OTLP_ENDPOINT_ENV,
        )


def reset_for_tests() -> None:
    """Forget which services were configured, and stop their exporters.

    Tests only. Without the shutdown, a test that configures an endpoint
    leaves batch processors retrying it on background threads for the rest of
    the run, which prints export failures long after the test that caused
    them. A suite that routinely prints ERROR teaches people to ignore ERROR,
    which is the habit issue #8 exists to prevent.
    """
    _configured.clear()
    while _providers:
        provider = _providers.pop()
        try:
            provider.shutdown()
        except Exception:  # noqa: BLE001 - teardown must not fail a test
            pass


def inject_trace_context(carrier: dict[str, str]) -> dict[str, str]:
    """Write the active W3C trace context into a message carrier.

    The Redis Streams hop carries its own context because no HTTP headers
    exist on it, so the payments consumer still joins the producing trace.
    """
    inject(carrier)
    return carrier


def extract_trace_context(carrier: dict[str, str]) -> Any:
    """Read a W3C trace context out of a consumed message."""
    return extract(carrier)


def current_trace_id() -> str:
    """The active trace id as 32 lowercase hex digits, or an empty string."""
    span: Span = trace.get_current_span()
    context = span.get_span_context()
    if not context.is_valid:
        return ""
    return format(context.trace_id, "032x")
