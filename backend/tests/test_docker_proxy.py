"""Task 44 acceptance, part 4: the proxy rejects create and exec.

Handing anything the Docker socket is handing it root on the host, so the
proxy is an allowlist of the operations the fault adapters need. Create and
exec are named in the criterion because they are the two that turn access
into arbitrary code execution -- but they are not special cases in the
implementation, merely absent, like everything else.
"""

from __future__ import annotations

import pytest

from chaos_platform.control.docker_proxy import (
    ALLOWED_OPERATIONS,
    DockerOperationRefused,
    DockerSocketProxy,
    is_permitted,
    normalise_path,
    permitted_operation,
)

CONTAINER = "chaos-demo-orders"


def _forwarder_recording_into(calls: list[tuple[str, str, bytes | None]]):
    def forward(method: str, path: str, body: bytes | None) -> str:
        calls.append((method, path, body))
        return "forwarded"

    return forward


# --------------------------------------------------------------------------
# The two the criterion names.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/containers/create"),
        ("POST", "/containers/create?name=evil"),
        ("POST", "/v1.43/containers/create"),
        ("POST", f"/containers/{CONTAINER}/exec"),
        ("POST", f"/v1.43/containers/{CONTAINER}/exec"),
        ("POST", "/exec/abc123/start"),
        ("GET", "/exec/abc123/json"),
    ],
)
def test_create_and_exec_are_refused(method: str, path: str) -> None:
    assert is_permitted(method, path) is False


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/build"),
        ("POST", "/commit"),
        ("POST", "/images/load"),
        ("POST", "/images/create"),
        ("DELETE", f"/containers/{CONTAINER}"),
        ("POST", "/volumes/create"),
        ("POST", "/networks/create"),
        ("POST", "/swarm/init"),
        ("GET", "/secrets"),
        ("POST", f"/containers/{CONTAINER}/attach"),
        ("POST", "/containers/prune"),
        ("GET", "/info"),
        ("GET", "/version"),
        ("GET", "/events"),
    ],
)
def test_every_other_route_to_the_host_is_refused(method: str, path: str) -> None:
    """An allowlist does not have to anticipate these, and that is the point.

    A blocklist would have to name each one, and the Docker API keeps adding
    more -- build, commit, images/load, each a route to the same place.
    """
    assert is_permitted(method, path) is False


# --------------------------------------------------------------------------
# What the adapters do need.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/_ping"),
        ("GET", "/containers/json"),
        ("GET", f"/containers/{CONTAINER}/json"),
        ("GET", f"/containers/{CONTAINER}/stats"),
        ("POST", f"/containers/{CONTAINER}/pause"),
        ("POST", f"/containers/{CONTAINER}/unpause"),
        ("POST", f"/containers/{CONTAINER}/kill"),
        ("POST", f"/containers/{CONTAINER}/stop"),
        ("POST", f"/containers/{CONTAINER}/start"),
        ("POST", f"/containers/{CONTAINER}/update"),
    ],
)
def test_the_operations_the_adapters_need_are_permitted(
    method: str, path: str
) -> None:
    """The control: refusing everything would pass every test above."""
    assert is_permitted(method, path) is True


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", f"/v1.43/containers/{CONTAINER}/json"),
        ("POST", f"/v1.41/containers/{CONTAINER}/pause"),
    ],
)
def test_a_versioned_path_is_matched_like_an_unversioned_one(
    method: str, path: str
) -> None:
    """Otherwise a rule written without the prefix would never match, and a
    rule written with it could be bypassed by dropping the version."""
    assert is_permitted(method, path) is True


def test_every_permitted_operation_names_the_adapter_that_needs_it() -> None:
    """So an operation whose adapter is gone can be found and removed."""
    for operation in ALLOWED_OPERATIONS:
        assert operation.needed_by.strip(), operation.pattern.pattern
        assert operation.summary.strip(), operation.pattern.pattern


def test_each_destructive_operation_has_its_inverse_permitted() -> None:
    """A fault the proxy can cause but not undo is not injectable safely."""
    pairs = [("pause", "unpause"), ("stop", "start")]

    for action, inverse in pairs:
        assert is_permitted("POST", f"/containers/{CONTAINER}/{action}")
        assert is_permitted("POST", f"/containers/{CONTAINER}/{inverse}")


# --------------------------------------------------------------------------
# Path handling that could be used to walk out of the allowlist.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        f"/containers/{CONTAINER}/pause/../../exec",
        "/containers/..%2f..%2fexec/json",
        f"/containers/{CONTAINER}/../create",
        "/containers//create",
        f"/containers/{CONTAINER}/exec#/pause",
    ],
)
def test_a_crafted_container_id_cannot_walk_to_another_endpoint(
    path: str,
) -> None:
    """The container-id pattern admits no slash and no dot segment, so
    /containers/{id}/stop cannot be bent into /exec."""
    assert is_permitted("POST", path) is False


def test_the_method_is_part_of_the_rule() -> None:
    """A GET rule must not admit a POST to the same path."""
    assert is_permitted("GET", "/containers/json") is True
    assert is_permitted("POST", "/containers/json") is False


def test_the_method_is_compared_case_insensitively() -> None:
    assert is_permitted("get", "/_ping") is True


def test_a_query_string_does_not_change_the_match() -> None:
    assert is_permitted("POST", f"/containers/{CONTAINER}/kill?signal=SIGKILL") is True


def test_normalising_strips_the_version_and_the_query() -> None:
    assert normalise_path("/v1.43/containers/json?all=1") == "/containers/json"
    assert normalise_path("/v1.43") == "/"


# --------------------------------------------------------------------------
# The proxy object.
# --------------------------------------------------------------------------


def test_a_permitted_request_is_forwarded() -> None:
    calls: list[tuple[str, str, bytes | None]] = []
    proxy = DockerSocketProxy(_forwarder_recording_into(calls))

    result = proxy.request("POST", f"/v1.43/containers/{CONTAINER}/pause")

    assert result == "forwarded"
    assert calls == [("POST", f"/containers/{CONTAINER}/pause", None)]


def test_a_refused_request_never_reaches_the_socket() -> None:
    """The assertion that matters: not merely that it raises, but that the
    forwarder -- the only thing that touches the socket -- is never called."""
    calls: list[tuple[str, str, bytes | None]] = []
    proxy = DockerSocketProxy(_forwarder_recording_into(calls))

    with pytest.raises(DockerOperationRefused):
        proxy.request("POST", "/containers/create", b'{"Image": "alpine"}')

    assert calls == []


def test_a_refused_request_is_recorded_for_the_caller() -> None:
    proxy = DockerSocketProxy(lambda *_: None)

    with pytest.raises(DockerOperationRefused):
        proxy.request("POST", f"/containers/{CONTAINER}/exec")

    assert proxy.refusals == [("POST", f"/containers/{CONTAINER}/exec")]


def test_the_refusal_explains_itself_without_quoting_a_body() -> None:
    """A refused body may hold whatever the caller sent; it is not echoed."""
    proxy = DockerSocketProxy(lambda *_: None)
    secret = b'{"Env": ["TOKEN=super-secret"]}'

    with pytest.raises(DockerOperationRefused) as caught:
        proxy.request("POST", "/containers/create", secret)

    assert "super-secret" not in str(caught.value)
    assert "fault adapters" in str(caught.value)


def test_permitted_operation_returns_the_entry_that_matched() -> None:
    operation = permitted_operation("POST", f"/containers/{CONTAINER}/update")

    assert operation is not None
    assert "cpu" in operation.needed_by


# --------------------------------------------------------------------------
# What is matched versus what is forwarded.
# --------------------------------------------------------------------------


def test_a_forwarded_request_keeps_its_query_string() -> None:
    """Found by task 13: the query carries arguments the operation needs.

    `/containers/{id}/kill?signal=SIGTERM` forwarded without its query is a
    SIGKILL, because that is Docker's default -- which would make a
    severity-3 service termination behave exactly like a severity-5 one and
    the severity scale lie about the difference.
    """
    # Arrange
    calls: list[tuple[str, str, bytes | None]] = []
    proxy = DockerSocketProxy(_forwarder_recording_into(calls))

    # Act
    proxy.request("POST", f"/v1.43/containers/{CONTAINER}/kill?signal=SIGTERM")

    # Assert: version gone, query intact.
    assert calls == [("POST", f"/containers/{CONTAINER}/kill?signal=SIGTERM", None)]


def test_the_query_still_does_not_change_which_rule_matches() -> None:
    """The other half: a query must not be a way past the allowlist."""
    assert is_permitted("POST", "/containers/create?name=x") is False
    assert is_permitted("GET", f"/containers/{CONTAINER}/json?size=1") is True


def test_stripping_the_version_leaves_the_query() -> None:
    from chaos_platform.control.docker_proxy import strip_version

    assert strip_version("/v1.43/containers/json?all=1") == "/containers/json?all=1"
    assert strip_version("/containers/json") == "/containers/json"
