"""Dependency failures, named so callers can act on them explicitly."""

from __future__ import annotations


class DependencyError(RuntimeError):
    """A hop to a dependency failed."""

    def __init__(self, hop: str, detail: str) -> None:
        super().__init__(f"{hop}: {detail}")
        self.hop = hop
        self.detail = detail


class DependencyTimeout(DependencyError):
    """A hop exceeded the timeout its policy allows."""


class DependencyUnavailable(DependencyError):
    """A hop failed for a reason other than the clock."""


class Overloaded(DependencyError):
    """The hop's concurrency limit is full, so the call was shed."""


class UpstreamRejected(RuntimeError):
    """The peer answered, and the answer was a refusal.

    Deliberately not a :class:`DependencyError`: a 404 or a 422 is a result,
    not an outage, and retrying it only doubles the load.
    """

    def __init__(self, hop: str, status_code: int, detail: str) -> None:
        super().__init__(f"{hop}: upstream returned {status_code}: {detail}")
        self.hop = hop
        self.status_code = status_code
        self.detail = detail
