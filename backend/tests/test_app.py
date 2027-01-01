"""Tests for the FastAPI application skeleton."""

import pytest
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from chaos_platform import SERVICE_NAME, __version__
from chaos_platform.app import create_app
from chaos_platform.settings import Settings, SettingsError, load_settings


def test_create_app_returns_app_titled_chaos_platform() -> None:
    # Arrange / Act
    app = create_app()

    # Assert
    assert app.title == "Chaos Platform"
    assert app.version == __version__


def test_root_endpoint_reports_service_name_and_version() -> None:
    # Arrange
    client = TestClient(create_app())

    # Act
    response = client.get("/")

    # Assert
    assert response.status_code == 200
    assert response.json() == {"service": SERVICE_NAME, "version": __version__}


def test_openapi_schema_is_served() -> None:
    # Arrange
    client = TestClient(create_app())

    # Act
    response = client.get("/openapi.json")

    # Assert
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Chaos Platform"


def test_app_refuses_to_boot_when_a_required_variable_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("CHAOS_DATABASE_URL")

    # Act
    with pytest.raises(SettingsError) as raised:
        create_app()

    # Assert: the operator is told which variable to set.
    assert "CHAOS_DATABASE_URL" in str(raised.value)


def test_app_refuses_to_boot_naming_every_missing_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("CHAOS_DATABASE_URL")
    monkeypatch.delenv("CHAOS_API_AUTH_TOKEN")

    # Act
    with pytest.raises(SettingsError) as raised:
        create_app()

    # Assert
    message = str(raised.value)
    assert "CHAOS_DATABASE_URL" in message
    assert "CHAOS_API_AUTH_TOKEN" in message


def test_app_exposes_the_loaded_settings_to_request_handlers() -> None:
    # Arrange / Act
    app = create_app()

    # Assert
    assert isinstance(app.state.settings, Settings)
    assert app.state.settings.api_host == "127.0.0.1"


def test_create_app_accepts_already_loaded_settings() -> None:
    # Arrange: an injected object is used as-is, without re-reading the env.
    settings = load_settings()

    # Act
    app = create_app(settings)

    # Assert
    assert app.state.settings is settings


# --- F11: the real import path, not just the factory ---


def test_importing_the_app_without_configuration_exits_non_zero(
    tmp_path: Path,
) -> None:
    # Arrange: uvicorn loads `chaos_platform.app:app`, so the module-level
    # build is the path that actually runs. The factory tests never touch it.
    empty_env = tmp_path / "empty_env_file"
    empty_env.write_text("")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("CHAOS_")
    }
    backend_root = Path(__file__).resolve().parents[1]
    # Pin the import path to this tree, not the editable install.
    environment["PYTHONPATH"] = str(backend_root / "src")
    environment["CHAOS_ENV_FILE"] = str(empty_env)
    environment["CHAOS_API_AUTH_TOKEN"] = "a-real-generated-token-0123"

    # Act
    result = subprocess.run(
        [sys.executable, "-c", "import chaos_platform.app"],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(Path(__file__).resolve().parents[1]),
    )

    # Assert
    assert result.returncode != 0
    assert "CHAOS_DATABASE_URL" in result.stderr
    assert "a-real-generated-token-0123" not in result.stderr


def test_the_documented_interactive_docs_are_served() -> None:
    # The module docstring names these alongside the root route, so they are
    # part of what it claims to expose rather than an accident.
    client = TestClient(create_app())

    for path in ("/docs", "/openapi.json"):
        assert client.get(path).status_code == 200
