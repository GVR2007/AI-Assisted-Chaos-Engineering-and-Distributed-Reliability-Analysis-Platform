"""One ASGI entrypoint for all four services.

The container image is identical for every service; ``DEMO_SERVICE`` picks
which application the factory builds. Run it with::

    uvicorn --factory demo_app.entrypoint:app_from_env
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from . import wiring
from .config import ServiceSettings, load_settings, required
from .peer_attribution import make_redis_request_hook, make_server_request_hook
from .services import gateway, inventory, orders, payments
from .telemetry import configure_telemetry
from .topology import proxy_endpoints

Builder = Callable[[ServiceSettings], FastAPI]


def _gateway(settings: ServiceSettings) -> FastAPI:
    return gateway.create_app(wiring.build_gateway_deps(settings))


def _orders(settings: ServiceSettings) -> FastAPI:
    return orders.create_app(wiring.build_orders_deps(settings))


def _inventory(settings: ServiceSettings) -> FastAPI:
    return inventory.create_app(wiring.build_inventory_deps(settings))


def _payments(settings: ServiceSettings) -> FastAPI:
    return payments.create_app(wiring.build_payments_deps(settings))


BUILDERS: dict[str, Builder] = {
    "gateway": _gateway,
    "orders": _orders,
    "inventory": _inventory,
    "payments": _payments,
}


def install_client_instrumentors() -> None:
    """Patch the outbound clients, so every hop carries the trace context.

    Installed whether or not anything is exporting: propagation is what makes
    one request one trace, and it has to hold before task 5's Collector
    exists. Calling it twice is a no-op the instrumentors handle themselves.

    Redis is given a request hook because it sets its peer attributes after
    the span has started, where ``PeerAttributionProcessor`` can no longer
    reach them. See :mod:`demo_app.peer_attribution`.
    """
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor

    HTTPXClientInstrumentor().instrument()
    AsyncPGInstrumentor().instrument()
    RedisInstrumentor().instrument(
        request_hook=make_redis_request_hook(proxy_endpoints())
    )


def install_server_instrumentor(app: FastAPI) -> None:
    """Continue the caller's trace instead of starting a new one.

    The server hook is given for the same reason Redis has one: the ASGI
    instrumentation sets its attributes and only then calls the hook, so a
    correction made earlier would be overwritten. Without it a request that
    arrived through a proxy leaves a server span naming the proxy.
    """
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app, server_request_hook=make_server_request_hook(proxy_endpoints())
    )


def build_app(service_name: str) -> FastAPI:
    """Build one service's application from the environment."""
    settings = load_settings(service_name)
    configure_telemetry(settings.telemetry)
    # Before the clients are constructed, so every one of them is patched.
    install_client_instrumentors()
    app = BUILDERS[service_name](settings)
    install_server_instrumentor(app)
    return app


def app_from_env() -> FastAPI:
    """The uvicorn factory target."""
    return build_app(required("DEMO_SERVICE"))
