"""Issue #8: a broken OTLP endpoint must not be silent.

Before the fix the OTel handler was the *only* root handler once an endpoint
was set. That disables Python's last-resort stderr output, so the exporter's
own "Failed to export" errors went into the pipeline that was failing, and a
down Collector looked exactly like a healthy quiet service. The root level
also stayed at WARNING, so `logger.info` reached nothing anywhere.
"""

from __future__ import annotations

import logging
import os

import pytest

from demo_app.config import ConfigError, TelemetrySettings
from demo_app.telemetry import (
    CONSOLE_HANDLER_NAME,
    configure_telemetry,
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
def _isolated_root_logger():
    """Telemetry setup touches the root logger, so snapshot and restore it."""
    reset_for_tests()
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    reset_for_tests()


def _console_handlers() -> list[logging.Handler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if getattr(handler, "name", None) == CONSOLE_HANDLER_NAME
    ]


def _settings(**kwargs) -> TelemetrySettings:
    base = {
        "service_name": "gateway",
        "otlp_endpoint": None,
        "export_interval_millis": 5000,
        "log_level": "INFO",
    }
    return TelemetrySettings(**{**base, **kwargs})


def test_a_console_handler_is_installed_when_nothing_is_exported() -> None:
    # Act
    configure_telemetry(_settings())

    # Assert: docker logs shows the service's warnings even with no Collector.
    assert len(_console_handlers()) == 1


def test_a_console_handler_is_installed_when_an_endpoint_is_set() -> None:
    """The regression that made a dead Collector silent."""
    # Act
    configure_telemetry(_settings(otlp_endpoint="http://127.0.0.1:1"))

    # Assert: the OTel handler is not the only way out any more.
    assert len(_console_handlers()) == 1


def test_the_root_level_comes_from_configuration_not_the_default_warning(
    caplog,
) -> None:
    # Act
    configure_telemetry(_settings(log_level="INFO"))

    # Assert: INFO records are emitted, where the default WARNING dropped them.
    assert logging.getLogger().level == logging.INFO


def test_a_debug_level_is_honoured() -> None:
    configure_telemetry(_settings(log_level="DEBUG"))

    assert logging.getLogger().level == logging.DEBUG


def test_configuring_twice_does_not_stack_console_handlers() -> None:
    # Arrange / Act: two services in one process, or a reload.
    configure_telemetry(_settings(service_name="orders"))
    reset_for_tests()
    configure_telemetry(_settings(service_name="inventory"))

    # Assert: one handler, not a duplicate line for every log record.
    assert len(_console_handlers()) == 1


def test_startup_announces_the_endpoint_it_chose(caplog) -> None:
    # Arrange
    caplog.set_level(logging.INFO)

    # Act
    configure_telemetry(_settings(otlp_endpoint="http://collector.test:4318"))

    # Assert: the operator can tell where traces are meant to go.
    assert "http://collector.test:4318" in caplog.text


def test_startup_announces_that_export_is_disabled(caplog) -> None:
    # Arrange
    caplog.set_level(logging.INFO)

    # Act
    configure_telemetry(_settings(otlp_endpoint=None))

    # Assert
    assert "disabled" in caplog.text.lower()


@pytest.mark.parametrize(
    "endpoint",
    [
        "collector:4318",         # no scheme at all
        "localhost:4317",         # the gRPC port, with the HTTP exporter
        "grpc://collector:4317",  # a scheme this exporter cannot speak
        "//collector:4318",       # scheme-relative
    ],
)
def test_an_endpoint_without_an_http_scheme_is_refused_at_load(endpoint: str) -> None:
    """A wrong endpoint must fail loudly at startup, not export into a void."""
    # Act / Assert
    with pytest.raises(ConfigError) as caught:
        TelemetrySettings.from_env(
            "gateway", {"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}
        )
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in str(caught.value)


@pytest.mark.parametrize(
    "endpoint", ["http://collector:4318", "https://collector.example:4318"]
)
def test_a_well_formed_endpoint_is_accepted(endpoint: str) -> None:
    settings = TelemetrySettings.from_env(
        "gateway", {"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}
    )

    assert settings.otlp_endpoint == endpoint


def test_an_empty_endpoint_still_means_export_is_off() -> None:
    """Task 5 has not built the Collector yet; empty must stay valid."""
    settings = TelemetrySettings.from_env("gateway", {})

    assert settings.otlp_endpoint is None


def test_an_unknown_log_level_is_refused() -> None:
    with pytest.raises(ConfigError) as caught:
        TelemetrySettings.from_env("gateway", {"DEMO_LOG_LEVEL": "CHATTY"})
    assert "DEMO_LOG_LEVEL" in str(caught.value)
