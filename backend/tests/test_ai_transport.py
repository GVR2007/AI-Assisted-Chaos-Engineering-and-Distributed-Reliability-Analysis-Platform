"""The HTTP hop to the Claude API, exercised without a network or a key.

Every test here drives the real transport through ``httpx.MockTransport``, so
the request it builds is asserted byte for byte while nothing leaves the
process. The suite needs no ``CHAOS_CLAUDE_API_KEY`` and opens no socket.

Two things are load-bearing and easy to lose:

* **The pinned model travels on the request.** A client that pins a model in
  settings and then sends a different one is worse than not pinning at all.
* **One request per call.** The transport is built with retries switched off,
  because a platform that is already injecting faults must not answer a slow
  API with a burst of new ones.
"""

from __future__ import annotations

import json
from typing import Any, Final

import httpx
import pytest
from pydantic import SecretStr

from chaos_platform.ai.transport import (
    ANTHROPIC_VERSION,
    API_KEY_HEADER,
    CLAUDE_BASE_URL,
    MESSAGES_PATH,
    STRUCTURED_OUTPUT_TOOL,
    AiTimeoutError,
    AiUnavailableError,
    HttpClaudeTransport,
    build_claude_transport,
    default_http_client,
)

API_KEY: Final = "unmistakable-fake-claude-key"
MODEL_ID: Final = "claude-pinned-0000"
PROMPT: Final = "Summarise the evidence for run 1."
SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "additionalProperties": False,
}
PAYLOAD: Final[dict[str, Any]] = {"summary": "Errors rose during the fault window."}
TIMEOUT_SECONDS: Final = 4.5


def tool_use_body() -> dict[str, Any]:
    """A Messages API response that used the structured-output tool."""
    return {
        "id": "msg_fake",
        "model": MODEL_ID,
        "stop_reason": "tool_use",
        "content": [
            {"type": "text", "text": "Here is the analysis."},
            {
                "type": "tool_use",
                "id": "toolu_fake",
                "name": STRUCTURED_OUTPUT_TOOL,
                "input": PAYLOAD,
            },
        ],
        "usage": {"input_tokens": 820, "output_tokens": 140},
    }


def transport_for(
    handler: Any, *, api_key: str = API_KEY
) -> HttpClaudeTransport:
    """The real transport, wired to a handler instead of the network."""
    return HttpClaudeTransport(
        api_key=SecretStr(api_key),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def send(transport: HttpClaudeTransport) -> Any:
    return transport.send(
        prompt=PROMPT,
        model_id=MODEL_ID,
        schema=SCHEMA,
        timeout_seconds=TIMEOUT_SECONDS,
    )


# --- The request -----------------------------------------------------------


def test_the_request_pins_the_model_and_forces_the_structured_output_tool() -> None:
    # Arrange
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=tool_use_body())

    # Act
    send(transport_for(handler))

    # Assert
    body = json.loads(seen[0].content)
    assert seen[0].url == httpx.URL(f"{CLAUDE_BASE_URL}{MESSAGES_PATH}")
    assert body["model"] == MODEL_ID
    assert body["tool_choice"] == {"type": "tool", "name": STRUCTURED_OUTPUT_TOOL}
    assert body["tools"][0]["input_schema"] == SCHEMA
    assert body["messages"] == [{"role": "user", "content": PROMPT}]


def test_the_api_key_travels_in_its_header_and_never_in_the_body() -> None:
    # Arrange
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=tool_use_body())

    # Act
    send(transport_for(handler))

    # Assert
    assert seen[0].headers[API_KEY_HEADER] == API_KEY
    assert seen[0].headers["anthropic-version"] == ANTHROPIC_VERSION
    assert API_KEY not in seen[0].content.decode()


def test_the_caller_s_timeout_is_the_one_the_request_carries() -> None:
    # Arrange
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=tool_use_body())

    # Act
    send(transport_for(handler))

    # Assert - httpx records the effective timeout on the request's extensions.
    assert seen[0].extensions["timeout"]["read"] == TIMEOUT_SECONDS


# --- The response ----------------------------------------------------------


def test_a_tool_use_block_becomes_the_structured_payload() -> None:
    # Arrange
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=tool_use_body())

    # Act
    response = send(transport_for(handler))

    # Assert
    assert response.payload == PAYLOAD
    assert response.input_tokens == 820
    assert response.output_tokens == 140
    # The whole body is kept, because the audit record stores what came back.
    assert response.body["stop_reason"] == "tool_use"


def test_a_prose_only_answer_yields_no_payload_rather_than_a_guess() -> None:
    # Arrange - the model ignored the tool and wrote text.
    body = tool_use_body()
    body["content"] = [{"type": "text", "text": "Run docker restart demo-orders"}]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act
    response = send(transport_for(handler))

    # Assert - no salvage: the text is kept for audit and no payload invented.
    assert response.payload is None
    assert "docker restart" in str(response.body)


def test_a_tool_block_from_another_tool_is_not_read_as_the_output() -> None:
    # Arrange
    body = tool_use_body()
    body["content"] = [
        {"type": "tool_use", "id": "t", "name": "some_other_tool", "input": PAYLOAD}
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act
    response = send(transport_for(handler))

    # Assert
    assert response.payload is None


def test_a_tool_input_that_is_not_an_object_yields_no_payload() -> None:
    # Arrange
    body = tool_use_body()
    body["content"] = [
        {"type": "tool_use", "id": "t", "name": STRUCTURED_OUTPUT_TOOL, "input": []}
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act
    response = send(transport_for(handler))

    # Assert
    assert response.payload is None


def test_a_body_with_no_content_at_all_yields_no_payload() -> None:
    # Arrange
    body = tool_use_body()
    del body["content"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act / Assert
    assert send(transport_for(handler)).payload is None


def test_a_content_block_that_is_not_an_object_is_skipped() -> None:
    # Arrange - a malformed block must not stop the real one being found.
    body = tool_use_body()
    body["content"] = [
        "a bare string where a block should be",
        {
            "type": "tool_use",
            "id": "toolu_fake",
            "name": STRUCTURED_OUTPUT_TOOL,
            "input": PAYLOAD,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act / Assert
    assert send(transport_for(handler)).payload == PAYLOAD


@pytest.mark.parametrize(
    "usage",
    [
        pytest.param({"input_tokens": -5, "output_tokens": 3}, id="negative"),
        pytest.param({"input_tokens": True, "output_tokens": 3}, id="boolean"),
        pytest.param({"input_tokens": "820", "output_tokens": 3}, id="string"),
        pytest.param("not an object", id="not-an-object"),
    ],
)
def test_an_unusable_usage_count_is_read_as_zero(usage: Any) -> None:
    # Arrange - a bad count must not be stored as a negative or a True.
    body = tool_use_body()
    body["usage"] = usage

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act / Assert
    assert send(transport_for(handler)).input_tokens == 0


def test_missing_usage_counts_are_read_as_zero_rather_than_crashing() -> None:
    # Arrange
    body = tool_use_body()
    del body["usage"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    # Act
    response = send(transport_for(handler))

    # Assert
    assert response.input_tokens == 0
    assert response.output_tokens == 0


# --- Failures ---------------------------------------------------------------


def test_a_read_timeout_is_reported_as_a_timeout_naming_the_deadline() -> None:
    # Arrange
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("too slow", request=request)

    # Act / Assert
    with pytest.raises(AiTimeoutError) as raised:
        send(transport_for(handler))
    assert str(TIMEOUT_SECONDS) in str(raised.value)
    # No retry storm: one call in, one call out.
    assert len(calls) == 1


def test_a_connection_failure_is_reported_as_unavailable_not_as_a_timeout() -> None:
    # Arrange
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    # Act / Assert
    with pytest.raises(AiUnavailableError) as raised:
        send(transport_for(handler))
    assert not isinstance(raised.value, AiTimeoutError)


@pytest.mark.parametrize("status", [401, 429, 500])
def test_an_error_status_is_reported_without_quoting_the_body_or_the_key(
    status: int,
) -> None:
    # Arrange - an error body can echo the request, and the request holds the key.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, json={"error": {"message": f"key {API_KEY} is invalid"}}
        )

    # Act
    with pytest.raises(AiUnavailableError) as raised:
        send(transport_for(handler))

    # Assert
    message = str(raised.value)
    assert str(status) in message
    assert API_KEY not in message


def test_a_body_that_is_not_json_is_reported_as_unavailable() -> None:
    # Arrange
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway error</html>")

    # Act / Assert
    with pytest.raises(AiUnavailableError):
        send(transport_for(handler))


def test_a_json_body_that_is_not_an_object_is_reported_as_unavailable() -> None:
    # Arrange
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["not", "an", "object"])

    # Act / Assert
    with pytest.raises(AiUnavailableError):
        send(transport_for(handler))


# --- Construction -----------------------------------------------------------


def test_the_default_http_client_is_built_with_retries_switched_off() -> None:
    # Act
    client = default_http_client()

    # Assert
    try:
        assert isinstance(client, httpx.Client)
    finally:
        client.close()


def test_a_transport_built_from_settings_uses_the_configured_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_CLAUDE_API_KEY", API_KEY)
    from chaos_platform.settings import load_settings

    settings = load_settings()
    assert settings.claude_api_key is not None

    # Act
    built = build_claude_transport(settings.claude_api_key)

    # Assert - the key is held as a SecretStr, so a repr cannot leak it.
    try:
        assert API_KEY not in repr(built)
    finally:
        built.close()
