"""Shared fixtures. Nothing here needs Docker or a live dependency.

One module does: test_observability_integration.py starts the real
Collector and Prometheus. It owns that setup itself and uses none of
these fixtures."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def asgi_client(app: FastAPI) -> httpx.AsyncClient:
    """An HTTP client that speaks to an app in-process."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://demo.test"
    )


@pytest.fixture
async def client_factory() -> AsyncIterator[object]:
    """Yields a factory that closes every client it made."""
    opened: list[httpx.AsyncClient] = []

    def make(app: FastAPI) -> httpx.AsyncClient:
        client = asgi_client(app)
        opened.append(client)
        return client

    yield make
    for client in opened:
        await client.aclose()
