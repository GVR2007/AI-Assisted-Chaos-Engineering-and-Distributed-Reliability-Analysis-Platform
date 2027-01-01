"""Service-to-service HTTP under a hop policy.

httpx is instrumented by OpenTelemetry, so the outgoing request carries the
W3C ``traceparent`` header and the callee continues the same trace.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from ..errors import DependencyTimeout, DependencyUnavailable, UpstreamRejected
from ..execute import ConcurrencyGate, call_with_policy
from ..policies import HopPolicy

SERVER_ERROR_FLOOR = 500
# How much of a refusal body travels back with the error. Enough to say
# what was refused, bounded so a large body cannot become the log.
REJECTION_DETAIL_LENGTH = 200


class ResilientHttpClient:
    """Calls one peer, applying that hop's timeout, retries and limit."""

    def __init__(
        self,
        policy: HopPolicy,
        base_url: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._policy = policy
        self._gate = ConcurrencyGate(policy)
        self._client = client or httpx.AsyncClient(
            base_url=base_url, timeout=policy.timeout_seconds
        )

    @property
    def policy(self) -> HopPolicy:
        return self._policy

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(self, path: str, headers: Mapping[str, str] | None = None) -> Any:
        return await self._call("GET", path, None, headers)

    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return await self._call("POST", path, payload, headers)

    async def _call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        async def attempt() -> Any:
            return await self._send(method, path, payload, headers)

        # `headers` is bound outside this closure on purpose: every attempt
        # sends the same values, which is what makes an idempotency key
        # stable across a retry (issue #6).
        return await call_with_policy(self._policy, attempt, gate=self._gate)

    async def _send(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            response = await self._client.request(
                method, path, json=payload, headers=dict(headers or {})
            )
        except httpx.TimeoutException as exc:
            raise DependencyTimeout(self._policy.name, str(exc) or "timed out") from exc
        except httpx.HTTPError as exc:
            raise DependencyUnavailable(self._policy.name, str(exc)) from exc
        return self._decode(response)

    def _decode(self, response: httpx.Response) -> Any:
        if response.status_code >= SERVER_ERROR_FLOOR:
            raise DependencyUnavailable(
                self._policy.name, f"peer returned {response.status_code}"
            )
        if response.is_error:
            raise UpstreamRejected(
                self._policy.name,
                response.status_code,
                response.text[:REJECTION_DETAIL_LENGTH],
            )
        return response.json()
