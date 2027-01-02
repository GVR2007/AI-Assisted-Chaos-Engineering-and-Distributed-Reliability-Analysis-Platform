"""A stand-in Docker daemon that models container state.

Enough of the ten operations the proxy admits to drive the adapter through
inject and restore without a daemon. It answers like Docker does -- a paused
container refuses a second pause, a restart policy survives until something
changes it -- because an adapter tested against a fake that accepts anything
proves only that it sends requests.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

CONTAINER_PATH = re.compile(r"^/containers/(?P<name>[^/]+)/(?P<action>[a-z]+)$")


@dataclass
class FakeContainer:
    running: bool = True
    paused: bool = False
    restart_policy: str = "unless-stopped"
    signals: list[str] = field(default_factory=list)


class FakeDockerDaemon:
    """Records every call and keeps plausible state for each container."""

    def __init__(self, containers: dict[str, FakeContainer] | None = None) -> None:
        self.containers = containers or {}
        self.calls: list[tuple[str, str]] = []
        self.fail_on: set[tuple[str, str]] = set()

    def __call__(self, method: str, path: str, body: bytes | None = None) -> Any:
        self.calls.append((method, path))
        if (method, path.split("?", 1)[0]) in self.fail_on:
            raise RuntimeError("the daemon refused this call")

        bare = path.split("?", 1)[0]
        if bare.endswith("/json"):
            return self._inspect(bare)
        match = CONTAINER_PATH.match(bare)
        if match is None:
            return None
        container = self._require(match.group("name"))
        action = match.group("action")
        if action == "pause":
            if container.paused:
                raise RuntimeError("Container is already paused")
            container.paused = True
        elif action == "unpause":
            if not container.paused:
                raise RuntimeError("Container is not paused")
            container.paused = False
        elif action == "kill":
            signal = _signal_of(path)
            container.signals.append(signal)
            # A real daemon stops the container, then the supervisor may
            # bring it back; the fake leaves it stopped so a restore has
            # something to do.
            container.running = False
            container.paused = False
        elif action == "start":
            container.running = True
        elif action == "stop":
            container.running = False
        elif action == "update" and body is not None:
            policy = json.loads(body).get("RestartPolicy", {}).get("Name")
            if policy:
                container.restart_policy = policy
        return None

    def _inspect(self, path: str) -> dict[str, Any]:
        name = path.removeprefix("/containers/").removesuffix("/json")
        container = self._require(name)
        return {
            "Name": f"/{name}",
            "State": {"Running": container.running, "Paused": container.paused},
            "HostConfig": {"RestartPolicy": {"Name": container.restart_policy}},
        }

    def _require(self, name: str) -> FakeContainer:
        if name not in self.containers:
            raise RuntimeError(f"No such container: {name}")
        return self.containers[name]

    def paths(self) -> list[str]:
        return [path.split("?", 1)[0] for _method, path in self.calls]


def _signal_of(path: str) -> str:
    _, _, query = path.partition("?")
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key == "signal":
            return value
    return "SIGKILL"
