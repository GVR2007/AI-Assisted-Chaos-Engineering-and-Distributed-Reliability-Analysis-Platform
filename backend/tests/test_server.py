"""The configured host, port and log level must reach the server."""

from __future__ import annotations

from typing import Any

import pytest

from chaos_platform.settings import load_settings


def test_serve_passes_the_configured_host_port_and_log_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_HOST", "127.0.0.1")
    monkeypatch.setenv("CHAOS_API_PORT", "9123")
    monkeypatch.setenv("CHAOS_LOG_LEVEL", "DEBUG")
    captured: dict[str, Any] = {}

    def fake_runner(target: str, **kwargs: Any) -> None:
        captured["target"] = target
        captured.update(kwargs)

    from chaos_platform.server import serve

    # Act
    serve(load_settings(), runner=fake_runner)

    # Assert - the defect was that these settings reached nothing at all
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 9123
    assert captured["log_level"] == "debug"


def test_serve_defaults_match_the_documented_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    for name in ("CHAOS_API_HOST", "CHAOS_API_PORT", "CHAOS_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    captured: dict[str, Any] = {}

    from chaos_platform.server import serve

    # Act
    serve(load_settings(), runner=lambda target, **kw: captured.update(kw))

    # Assert - localhost bind is deliberate, not uvicorn's accidental default
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8000
