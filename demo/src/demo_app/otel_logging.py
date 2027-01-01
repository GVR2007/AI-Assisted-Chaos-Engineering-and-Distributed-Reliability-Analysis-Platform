"""A stdlib-``logging`` bridge onto the OpenTelemetry logs signal.

The SDK dropped its own ``LoggingHandler`` in 1.46, so the demo carries this
small handler instead of pinning an older SDK. Records emitted inside a span
pick up that span's context, which is what puts a service's logs on the same
trace as its spans.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from opentelemetry.logs import SeverityNumber

# The mapping the OpenTelemetry logs specification gives for Python levels.
SEVERITY_BY_LEVEL: dict[int, SeverityNumber] = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}


def severity_of(levelno: int) -> SeverityNumber:
    """The nearest severity at or below ``levelno``."""
    known = sorted(SEVERITY_BY_LEVEL)
    chosen = known[0]
    for level in known:
        if levelno >= level:
            chosen = level
    return SEVERITY_BY_LEVEL[chosen]


class OTelLoggingHandler(logging.Handler):
    """Forwards ``logging`` records to a logger provider."""

    def __init__(self, logger_provider: Any, level: int = logging.INFO) -> None:
        super().__init__(level)
        self._logger_provider = logger_provider

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._logger_provider.get_logger(record.name).emit(
                severity_number=severity_of(record.levelno),
                severity_text=record.levelname,
                body=self.format(record),
                attributes={
                    "code.function": record.funcName,
                    "code.lineno": record.lineno,
                    "logger.name": record.name,
                },
            )
        except Exception:  # noqa: BLE001 - logging must never break the caller
            self.handleError(record)


class StderrHandler(logging.StreamHandler):
    """A console handler that resolves ``sys.stderr`` when it emits.

    ``logging.StreamHandler()`` captures the stream object at construction.
    A process that replaces ``sys.stderr`` afterwards -- a supervisor, a test
    runner -- then writes to a stream nobody is reading, or to a closed one.
    Looking it up per record keeps the console output where stderr actually
    points, which is the whole point of issue #8's fix.
    """

    def __init__(self) -> None:
        super().__init__(stream=sys.stderr)

    @property
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, value: Any) -> None:
        """Ignored: the stream is always whatever ``sys.stderr`` is now."""
