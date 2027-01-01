"""The profile-control API the orchestrator drives.

Four routes and no more. The generator exposes *what profile is running* and
*switch to this one*; it does not expose "run for 120s then stop", because
stage boundaries belong to the orchestrator and a generator that knew about
stages would be a second place runs are sequenced.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..policies import GATEWAY_TO_ORDERS
from ..services.common import add_identity_routes
from .driver import CHECKOUT_PAYLOAD, TrafficDriver
from .profiles import (
    DEFAULT_PROFILE_NAME,
    PROFILES,
    UnknownProfileError,
)

SERVICE_NAME: Final = "traffic"
LOGGER: Final = logging.getLogger(__name__)

CREATED: Final = 201
BAD_REQUEST: Final = 400


class ProfileRequest(BaseModel):
    """Which profile to run next."""

    model_config = ConfigDict(extra="forbid")

    profile: str = Field(min_length=1, max_length=64)


def build_sender(client: httpx.AsyncClient) -> Any:
    """One checkout against the gateway, reporting only whether it worked."""

    async def send() -> bool:
        response = await client.post("/checkout", json=CHECKOUT_PAYLOAD)
        return response.status_code == CREATED

    return send


def create_app(
    driver: TrafficDriver | None = None,
    *,
    gateway_url: str = "",
    run_driver: bool = True,
) -> FastAPI:
    """Build the traffic service. Tests inject a driver and disable the loop."""
    client: httpx.AsyncClient | None = None
    resolved = driver
    if resolved is None:
        client = httpx.AsyncClient(
            base_url=gateway_url, timeout=GATEWAY_TO_ORDERS.timeout_seconds
        )
        resolved = TrafficDriver(
            send=build_sender(client),
            # monotonic, not the event loop's clock: create_app runs before
            # there is a loop, and a wall clock moved backwards would make
            # an elapsed window negative.
            clock=time.monotonic,
            sleep=asyncio.sleep,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task: asyncio.Task[None] | None = None
        if run_driver:
            task = asyncio.create_task(resolved.run_forever())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await resolved.drain()
            if client is not None:
                await client.aclose()

    app = FastAPI(title="demo-traffic", version="0.1.0", lifespan=lifespan)
    add_identity_routes(app, SERVICE_NAME)
    app.state.driver = resolved

    @app.get("/profile")
    def read_profile() -> dict[str, Any]:
        """What is running now."""
        profile = resolved.profile
        return {
            "profile": profile.name,
            "requests_per_second": profile.requests_per_second,
            "description": profile.description,
        }

    @app.post("/profile")
    def select_profile(request: ProfileRequest) -> dict[str, Any]:
        """Switch profiles. The only thing that changes the load."""
        try:
            chosen = resolved.select(request.profile)
        except UnknownProfileError as refusal:
            raise HTTPException(
                status_code=BAD_REQUEST, detail=str(refusal)
            ) from None
        return {
            "profile": chosen.name,
            "requests_per_second": chosen.requests_per_second,
        }

    @app.get("/profiles")
    def list_profiles() -> dict[str, Any]:
        """Every profile, so an operator need not read the source."""
        return {
            "profiles": [
                {
                    "profile": profile.name,
                    "requests_per_second": profile.requests_per_second,
                    "concurrency": profile.concurrency,
                    "description": profile.description,
                }
                for profile in PROFILES.values()
            ],
            "default": DEFAULT_PROFILE_NAME,
        }

    @app.get("/stats")
    def read_stats() -> dict[str, Any]:
        """Counts since the current profile was selected."""
        return resolved.stats()

    return app
