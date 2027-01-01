"""Fault adapters: the only things that change the system under test.

Adapters decide nothing about what is permitted. The allowlist
(:mod:`chaos_platform.faults`) decides what may run and with what parameters,
:mod:`chaos_platform.targets` decides what may be touched, and the socket
proxy (:mod:`chaos_platform.control.docker_proxy`) decides which daemon
operations are even reachable.
"""

from .base import (
    AdapterError,
    FaultAdapter,
    Injection,
    InjectionFailed,
    RestoreFailed,
    UnsupportedFaultError,
)
from .docker import DockerAdapter, should_be_paused
from .socket_transport import (
    DockerTransportError,
    UnixSocketForwarder,
)

__all__ = [
    "AdapterError",
    "DockerAdapter",
    "DockerTransportError",
    "FaultAdapter",
    "Injection",
    "InjectionFailed",
    "RestoreFailed",
    "UnixSocketForwarder",
    "UnsupportedFaultError",
    "should_be_paused",
]
