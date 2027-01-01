"""Wiring: one image, four applications, no connection made at build time."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI

from demo_app import wiring
from demo_app.config import ConfigError, load_settings
from demo_app.entrypoint import BUILDERS, app_from_env, build_app
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
)
from fakes import FakePool, FakeRedis

DEMO_ENV = {
    "DEMO_POSTGRES_USER": "demo_app_user",
    "DEMO_POSTGRES_PASSWORD": "demo_app_local_placeholder",
    "DEMO_POSTGRES_HOST": "demo-postgres",
    "DEMO_POSTGRES_DB": "demo_app",
    "DEMO_REDIS_HOST": "demo-redis",
    "DEMO_ORDERS_URL": "http://orders:8000",
    "DEMO_INVENTORY_URL": "http://inventory:8000",
}


@pytest.fixture
def demo_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in DEMO_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("DEMO_SERVICE", raising=False)


def _fakes() -> dict[str, Any]:
    return {
        "pool_factory": lambda dsn: FakePool(),
        "redis_factory": lambda url: FakeRedis(),
    }


def test_there_is_a_builder_for_every_service() -> None:
    from demo_app.config import SERVICE_NAMES

    assert set(BUILDERS) == set(SERVICE_NAMES)


def test_the_gateway_is_wired_to_the_orders_hop() -> None:
    settings = load_settings("gateway", DEMO_ENV)

    deps = wiring.build_gateway_deps(settings)

    assert deps.orders.policy is GATEWAY_TO_ORDERS


def test_orders_is_wired_to_all_three_of_its_hops() -> None:
    settings = load_settings("orders", DEMO_ENV)

    deps = wiring.build_orders_deps(settings, **_fakes())

    assert deps.inventory.policy is ORDERS_TO_INVENTORY
    assert deps.repository.policy is ORDERS_TO_POSTGRES
    assert deps.payments.policy is ORDERS_TO_PAYMENTS


def test_inventory_is_wired_to_redis_with_its_postgres_fallback() -> None:
    settings = load_settings("inventory", DEMO_ENV)

    deps = wiring.build_inventory_deps(settings, **_fakes())

    assert deps.cache.policy is INVENTORY_TO_REDIS
    assert deps.cache.policy.fallback == "postgres"
    assert deps.repository.policy.timeout_seconds == 5.0


def test_payments_is_wired_to_its_consumer_and_table() -> None:
    settings = load_settings("payments", DEMO_ENV)

    deps = wiring.build_payments_deps(settings, **_fakes())

    assert deps.consumer is not None
    assert deps.repository.policy.timeout_seconds == 5.0


def test_a_service_that_needs_postgres_refuses_to_build_without_a_dsn() -> None:
    settings = load_settings("gateway", DEMO_ENV)

    with pytest.raises(ValueError, match="Postgres DSN is required"):
        wiring.build_orders_deps(settings, **_fakes())


@pytest.mark.parametrize("service", ["gateway", "orders", "inventory", "payments"])
def test_every_service_builds_from_the_environment(
    service: str, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: stub the drivers so building connects to nothing.
    monkeypatch.setattr(wiring, "_pool", lambda dsn, factory=None: FakePool())
    monkeypatch.setattr(wiring, "_redis", lambda url, factory=None: FakeRedis())

    # Act
    app = build_app(service)

    # Assert
    assert isinstance(app, FastAPI)


def test_the_uvicorn_factory_reads_the_service_from_the_environment(
    demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_SERVICE", "gateway")

    assert isinstance(app_from_env(), FastAPI)


def test_the_uvicorn_factory_refuses_to_guess_the_service(demo_env: None) -> None:
    with pytest.raises(ConfigError, match="DEMO_SERVICE"):
        app_from_env()


def test_a_built_app_continues_the_callers_trace(
    demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: propagation must work before any Collector exists, so the
    # server instrumentor is attached regardless of the export endpoint.
    monkeypatch.setattr(wiring, "_pool", lambda dsn, factory=None: FakePool())
    monkeypatch.setattr(wiring, "_redis", lambda url, factory=None: FakeRedis())

    # Act
    app = build_app("inventory")

    # Assert
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is True
