"""The logging bridge: the third signal, on the same trace as the spans."""

from __future__ import annotations

import logging

import pytest
from opentelemetry.logs import SeverityNumber

from demo_app.otel_logging import OTelLoggingHandler, severity_of


class RecordingLogger:
    def __init__(self) -> None:
        self.emitted: list[dict[str, object]] = []

    def emit(self, **kwargs: object) -> None:
        self.emitted.append(kwargs)


class RecordingProvider:
    def __init__(self, logger: RecordingLogger | None = None) -> None:
        self.logger = logger or RecordingLogger()
        self.names: list[str] = []

    def get_logger(self, name: str) -> RecordingLogger:
        self.names.append(name)
        return self.logger


def _record(level: int = logging.WARNING, message: str = "redis hop failed") -> logging.LogRecord:
    return logging.LogRecord(
        name="demo_app.services.inventory",
        level=level,
        pathname=__file__,
        lineno=42,
        msg=message,
        args=(),
        exc_info=None,
        func="_read",
    )


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        (logging.DEBUG, SeverityNumber.DEBUG),
        (logging.INFO, SeverityNumber.INFO),
        (logging.WARNING, SeverityNumber.WARN),
        (logging.ERROR, SeverityNumber.ERROR),
        (logging.CRITICAL, SeverityNumber.FATAL),
        (logging.CRITICAL + 10, SeverityNumber.FATAL),
        (1, SeverityNumber.DEBUG),
    ],
)
def test_python_levels_map_onto_otel_severities(
    level: int, expected: SeverityNumber
) -> None:
    assert severity_of(level) is expected


def test_a_record_reaches_the_logger_provider_with_its_source() -> None:
    # Arrange
    provider = RecordingProvider()
    handler = OTelLoggingHandler(provider)

    # Act
    handler.emit(_record())

    # Assert
    assert provider.names == ["demo_app.services.inventory"]
    emitted = provider.logger.emitted[0]
    assert emitted["severity_text"] == "WARNING"
    assert emitted["severity_number"] is SeverityNumber.WARN
    assert emitted["body"] == "redis hop failed"
    assert emitted["attributes"]["code.lineno"] == 42


def test_a_broken_provider_never_breaks_the_caller() -> None:
    # Arrange
    class Exploding:
        def get_logger(self, name: str) -> object:
            raise RuntimeError("no provider")

    handler = OTelLoggingHandler(Exploding())
    handler.handleError = lambda record: None  # type: ignore[method-assign]

    # Act / Assert: emit swallows it, because logging must not raise.
    handler.emit(_record())


def test_the_handler_defaults_to_info_level() -> None:
    assert OTelLoggingHandler(RecordingProvider()).level == logging.INFO
