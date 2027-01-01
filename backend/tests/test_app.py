"""Tests for the FastAPI application skeleton."""

from fastapi.testclient import TestClient

from chaos_platform import SERVICE_NAME, __version__
from chaos_platform.app import create_app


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
