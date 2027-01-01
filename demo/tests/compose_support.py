"""Parsing helpers shared by the compose tests.

A compose port mapping is ``[HOST_IP:][HOST_PORT:]CONTAINER_PORT`` and any
part may be a ``${VAR:-default}`` interpolation that contains a colon of its
own. Splitting naively tears those in half, which is how the original helper
came to misparse a mapping once a host ip was added (issue #7).
"""

from __future__ import annotations

import re
from typing import Any

INTERPOLATION = re.compile(r"^\$\{(?P<name>[A-Z0-9_]+):-(?P<default>[^}]*)\}$")
PLACEHOLDER = re.compile(r"\$\{[^}]*\}")
_MASK = re.compile(r"\x00(\d+)\x00")


def segments(mapping: str) -> list[str]:
    """Split on colons, treating every ``${...}`` interpolation as atomic."""
    found: list[str] = []

    def stash(match: re.Match[str]) -> str:
        found.append(match.group(0))
        return f"\x00{len(found) - 1}\x00"

    masked = PLACEHOLDER.sub(stash, mapping)
    return [
        _MASK.sub(lambda m: found[int(m.group(1))], part)
        for part in masked.split(":")
    ]


def published_ports(service: dict[str, Any]) -> list[tuple[str, str]]:
    """Every published port as ``(host_ip, host_port)``.

    With no host ip Docker binds every interface, reported here as ``""``.
    """
    parsed: list[tuple[str, str]] = []
    for mapping in service.get("ports", []):
        parts = segments(str(mapping))
        if len(parts) >= 3:
            parsed.append((parts[0], parts[1]))
        elif len(parts) == 2:
            parsed.append(("", parts[0]))
        else:
            parsed.append(("", ""))
    return parsed


def host_ports(service: dict[str, Any]) -> list[str]:
    """Just the host port of each published mapping."""
    return [port for _ip, port in published_ports(service) if port]


def default_of(value: str) -> str:
    """The default baked into a ``${VAR:-default}`` interpolation."""
    match = INTERPOLATION.match(str(value))
    assert match is not None, f"{value!r} is not a ${{VAR:-default}} interpolation"
    return match.group("default")


def variable_of(value: str) -> str:
    match = INTERPOLATION.match(str(value))
    assert match is not None, f"{value!r} is not a ${{VAR:-default}} interpolation"
    return match.group("name")


def without_comments(text: str) -> str:
    """Drop ``#`` and ``--`` comment lines, so prose is not scanned as code."""
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith("--"):
            continue
        kept.append(line)
    return "\n".join(kept)
