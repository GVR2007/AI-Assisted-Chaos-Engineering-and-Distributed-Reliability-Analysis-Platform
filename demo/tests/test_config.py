"""Configuration: every credential comes from a DEMO_* variable or not at all."""

from __future__ import annotations

import pytest

from demo_app.config import (
    ConfigError,
    ServiceSettings,
    TelemetrySettings,
    load_settings,
    optional,
    required,
)

DEMO_DB = {
    "DEMO_POSTGRES_USER": "demo_app_user",
    "DEMO_POSTGRES_PASSWORD": "demo_app_local_placeholder",
    "DEMO_POSTGRES_HOST": "demo-postgres",
    "DEMO_POSTGRES_DB": "demo_app",
}
DEMO_REDIS = {"DEMO_REDIS_HOST": "demo-redis"}


def test_a_missing_required_variable_names_itself() -> None:
    with pytest.raises(ConfigError, match="DEMO_POSTGRES_PASSWORD"):
        required("DEMO_POSTGRES_PASSWORD", {})


def test_a_blank_required_variable_counts_as_missing() -> None:
    with pytest.raises(ConfigError, match="DEMO_SERVICE"):
        required("DEMO_SERVICE", {"DEMO_SERVICE": "   "})


def test_optional_falls_back_to_its_default() -> None:
    assert optional("DEMO_POSTGRES_PORT", "5432", {}) == "5432"
    assert optional("DEMO_POSTGRES_PORT", "5432", {"DEMO_POSTGRES_PORT": "6543"}) == "6543"


def test_an_unset_otlp_endpoint_turns_export_off() -> None:
    telemetry = TelemetrySettings.from_env("gateway", {})

    assert telemetry.otlp_endpoint is None
    assert telemetry.export_interval_millis == 5000


def test_a_trailing_slash_on_the_endpoint_is_trimmed() -> None:
    telemetry = TelemetrySettings.from_env(
        "gateway", {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318/"}
    )

    assert telemetry.otlp_endpoint == "http://collector:4318"


def test_the_gateway_needs_only_the_orders_url() -> None:
    settings = load_settings("gateway", {"DEMO_ORDERS_URL": "http://orders:8000"})

    assert settings.orders_base_url == "http://orders:8000"
    assert settings.postgres_dsn is None


def test_orders_builds_its_dsn_from_the_demo_variables_only() -> None:
    environ = {**DEMO_DB, **DEMO_REDIS, "DEMO_INVENTORY_URL": "http://inventory:8000"}

    settings = load_settings("orders", environ)

    assert settings.postgres_dsn == (
        "postgresql://demo_app_user:demo_app_local_placeholder"
        "@demo-postgres:5432/demo_app"
    )
    assert settings.redis_url == "redis://demo-redis:6379/0"


def test_inventory_needs_both_dependencies() -> None:
    settings = load_settings("inventory", {**DEMO_DB, **DEMO_REDIS})

    assert settings.postgres_dsn is not None
    assert settings.redis_url is not None
    assert settings.inventory_base_url is None


def test_payments_needs_both_dependencies() -> None:
    settings = load_settings("payments", {**DEMO_DB, **DEMO_REDIS})

    assert settings.postgres_dsn is not None
    assert settings.redis_url is not None


def test_a_platform_postgres_variable_cannot_satisfy_the_demo() -> None:
    # Arrange: the platform's own variables are not namespaced DEMO_*, so
    # setting them leaves the demo unconfigured rather than quietly sharing
    # the platform's database.
    environ = {
        "POSTGRES_USER": "chaos_platform",
        "POSTGRES_PASSWORD": "platform_local_placeholder",
        "POSTGRES_HOST": "platform-postgres",
        "POSTGRES_DB": "chaos_platform",
        **DEMO_REDIS,
    }

    # Act / Assert
    with pytest.raises(ConfigError, match="DEMO_POSTGRES_USER"):
        load_settings("inventory", environ)


def test_an_unknown_service_is_refused() -> None:
    with pytest.raises(ConfigError, match="unknown service"):
        load_settings("collector", {})


def test_settings_are_frozen() -> None:
    settings = load_settings("gateway", {"DEMO_ORDERS_URL": "http://orders:8000"})

    with pytest.raises(AttributeError):
        settings.orders_base_url = "http://elsewhere"  # type: ignore[misc]
    assert isinstance(settings, ServiceSettings)
