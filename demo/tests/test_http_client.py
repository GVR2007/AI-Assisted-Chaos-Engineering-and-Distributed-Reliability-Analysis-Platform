"""The HTTP hop client: error translation and the retry budget over the wire."""

from __future__ import annotations

import httpx
import pytest

from demo_app.clients.http import ResilientHttpClient
from demo_app.errors import DependencyTimeout, DependencyUnavailable, UpstreamRejected
from demo_app.policies import GATEWAY_TO_ORDERS, ORDERS_TO_INVENTORY


def _client(policy, handler) -> ResilientHttpClient:
    transport = httpx.MockTransport(handler)
    return ResilientHttpClient(
        policy,
        client=httpx.AsyncClient(
            transport=transport,
            base_url="http://peer.test",
            timeout=policy.timeout_seconds,
        ),
    )


async def test_a_successful_call_returns_the_decoded_body() -> None:
    client = _client(
        GATEWAY_TO_ORDERS, lambda _: httpx.Response(201, json={"order_id": "abc"})
    )

    assert await client.post_json("/orders", {"sku": "x"}) == {"order_id": "abc"}
    await client.aclose()


async def test_a_timeout_is_retried_once_and_then_reported_as_a_timeout() -> None:
    # Arrange
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("too slow", request=request)

    client = _client(GATEWAY_TO_ORDERS, handler)

    # Act / Assert
    with pytest.raises(DependencyTimeout):
        await client.post_json("/orders", {})
    assert calls == GATEWAY_TO_ORDERS.attempts == 2
    await client.aclose()


async def test_a_peer_500_is_a_dependency_failure_and_uses_the_retry_budget() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="boom")

    client = _client(GATEWAY_TO_ORDERS, handler)

    with pytest.raises(DependencyUnavailable, match="peer returned 500"):
        await client.post_json("/orders", {})
    assert calls == 2
    await client.aclose()


async def test_a_peer_404_is_an_answer_and_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="unknown sku")

    client = _client(ORDERS_TO_INVENTORY, handler)

    with pytest.raises(UpstreamRejected) as seen:
        await client.get_json("/stock/nope")
    assert seen.value.status_code == 404
    assert calls == 1
    await client.aclose()


async def test_a_transport_failure_becomes_a_dependency_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(ORDERS_TO_INVENTORY, handler)

    with pytest.raises(DependencyUnavailable):
        await client.get_json("/stock/demo-widget")
    await client.aclose()


def test_the_client_exposes_the_policy_it_enforces() -> None:
    client = ResilientHttpClient(GATEWAY_TO_ORDERS, base_url="http://peer.test")

    assert client.policy is GATEWAY_TO_ORDERS
