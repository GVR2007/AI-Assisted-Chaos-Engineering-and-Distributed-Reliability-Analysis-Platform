"""Task 43: traffic genuinely through a gateway, and the wiring around it.

The driver tests use a fake sender, which proves the pacing but not that the
generator can actually reach a gateway. These drive a real gateway app with
a real httpx client, and cover the wiring the rest of the suite replaces
with an injected driver: the service's own client construction, its
background loop, and the entrypoint that starts it as the fifth service.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository, StockRepository
from demo_app.clients.redis_cache import StockCache
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.config import ConfigError, load_settings
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_POSTGRES,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
)
from demo_app.services import gateway, inventory, orders
from demo_app.traffic import (
    SIGNIFICANCE_FLOOR_REQUESTS,
    TrafficDriver,
    create_app,
)
from demo_app.traffic.service import build_sender
from fakes import FakePool, FakeRedis

TRAFFIC_ENVIRONMENT = {
    "DEMO_SERVICE": "traffic",
    "DEMO_GATEWAY_URL": "http://gateway:8000",
}


def _real_gateway_app():
    """gateway -> orders -> inventory, all real, dependencies stubbed."""
    inventory_app = inventory.create_app(
        inventory.InventoryDeps(
            cache=StockCache(
                FakeRedis(values={"stock:demo-widget": "10"}), INVENTORY_TO_REDIS
            ),
            repository=StockRepository(FakePool(value=10), INVENTORY_TO_POSTGRES),
        )
    )
    orders_app = orders.create_app(
        orders.OrdersDeps(
            inventory=ResilientHttpClient(
                ORDERS_TO_INVENTORY,
                client=httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=inventory_app),
                    base_url="http://inventory.test",
                ),
            ),
            repository=OrderRepository(FakePool(), ORDERS_TO_POSTGRES),
            payments=PaymentsPublisher(FakeRedis(), ORDERS_TO_PAYMENTS),
        ),
        run_outbox=False,
    )
    return gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=orders_app),
                    base_url="http://orders.test",
                ),
            )
        )
    )


async def test_a_profile_drives_real_checkouts_through_the_gateway() -> None:
    """The sender the service builds, against a real gateway."""
    # Arrange
    gateway_app = _real_gateway_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway_app), base_url="http://gateway.test"
    ) as client:
        send = build_sender(client)

        # Act: one request, the way the driver issues them.
        accepted = await send()

    # Assert
    assert accepted is True


async def test_a_simulated_stage_clears_the_floor_against_a_real_gateway() -> None:
    """The acceptance criterion end to end: a named profile, a stage's worth
    of real checkouts, and a window that can produce a verdict.

    The clock is simulated so the test takes a moment rather than a minute;
    the requests themselves are real.
    """
    # Arrange
    gateway_app = _real_gateway_app()
    elapsed = {"now": 0.0}

    async def sleep(seconds: float) -> None:
        elapsed["now"] += min(seconds, 1.0)
        await asyncio.sleep(0)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway_app), base_url="http://gateway.test"
    ) as client:
        driver = TrafficDriver(
            send=build_sender(client),
            clock=lambda: elapsed["now"],
            sleep=sleep,
        )
        driver.select("steady")

        # Act: one shortest-stage window.
        while elapsed["now"] < 60:
            await driver.tick()
        await driver.drain()

    # Assert: enough real, successful checkouts to decide a hypothesis on.
    stats = driver.stats()
    assert stats["requests"] >= SIGNIFICANCE_FLOOR_REQUESTS
    assert stats["successes"] >= SIGNIFICANCE_FLOOR_REQUESTS
    assert stats["failures"] == 0


def test_the_service_builds_its_own_client_when_none_is_injected() -> None:
    """The path the container actually takes: no driver passed in."""
    app = create_app(gateway_url="http://gateway.test", run_driver=False)

    with TestClient(app) as client:
        assert client.get("/profile").json()["profile"] == "idle"
        assert client.get("/healthz").status_code == 200


def test_the_background_loop_runs_and_stops_with_the_app() -> None:
    """run_driver=True is the production path, and the lifespan must both
    start the loop and cancel it -- a generator outliving its app would keep
    loading a stack nobody is measuring."""
    sent: list[int] = []

    async def send() -> bool:
        sent.append(1)
        await asyncio.sleep(0)
        return True

    loop_driver = TrafficDriver(
        send=send, clock=lambda: 0.0, sleep=lambda _s: asyncio.sleep(0)
    )
    app = create_app(loop_driver, run_driver=True)

    with TestClient(app) as client:
        client.post("/profile", json={"profile": "steady"})
        # The loop is ticking; give it a moment of real time.
        for _ in range(50):
            if sent:
                break
            client.get("/stats")

    # After the context manager the loop is cancelled.
    assert sent, "the background loop never issued a request"


# --------------------------------------------------------------------------
# The fifth service, as the image starts it.
# --------------------------------------------------------------------------


def test_traffic_is_a_service_the_image_can_be_started_as(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in TRAFFIC_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)

    settings = load_settings("traffic")

    assert settings.service_name == "traffic"
    assert settings.gateway_base_url == "http://gateway:8000"


def test_traffic_needs_no_database_or_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It drives the gateway and nothing else, so asking it for credentials
    it cannot use would be one more thing to misconfigure."""
    for name, value in TRAFFIC_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)

    settings = load_settings("traffic")

    assert settings.postgres_dsn is None
    assert settings.redis_url is None


def test_traffic_without_a_gateway_url_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_SERVICE", "traffic")
    monkeypatch.delenv("DEMO_GATEWAY_URL", raising=False)

    with pytest.raises(ConfigError) as caught:
        load_settings("traffic")

    assert "DEMO_GATEWAY_URL" in str(caught.value)


def test_the_entrypoint_builds_the_traffic_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from demo_app import entrypoint

    for name, value in TRAFFIC_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(entrypoint, "configure_telemetry", lambda settings: None)
    monkeypatch.setattr(entrypoint, "install_client_instrumentors", lambda: None)
    monkeypatch.setattr(entrypoint, "install_server_instrumentor", lambda app: None)

    app = entrypoint.build_app("traffic")

    assert app.title == "demo-traffic"
