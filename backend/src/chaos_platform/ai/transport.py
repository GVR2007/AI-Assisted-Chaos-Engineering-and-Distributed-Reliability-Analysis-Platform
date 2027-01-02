"""The HTTP hop to the Claude Messages API, and nothing else.

This module knows how to ask and how to fail. It does not know what a valid
answer means -- that is :mod:`boundary`'s job -- so a compromised or
misbehaving API cannot talk its way past the checks by confusing the layer
that speaks to it.

Two properties are the reason this is a module rather than three lines inside
the client:

* **One request per call.** The HTTP transport is built with retries switched
  off and the client never loops. A platform that is deliberately degrading
  infrastructure must not answer a slow API with a burst of new requests, and
  design section 11 puts nothing in the critical path behind this call.
* **Nothing leaks.** The key is held as a ``SecretStr`` and travels only in
  its header. An error body is never quoted in an exception, because an API
  error commonly echoes the request that caused it, and that request carries
  the key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final, Mapping, Protocol

import httpx
from pydantic import SecretStr

LOGGER: Final = logging.getLogger(__name__)

CLAUDE_BASE_URL: Final = "https://api.anthropic.com"
MESSAGES_PATH: Final = "/v1/messages"
ANTHROPIC_VERSION: Final = "2023-06-01"
API_KEY_HEADER: Final = "x-api-key"
JSON_CONTENT_TYPE: Final = "application/json"

#: The tool the model is forced to call. Forcing a tool call is how the
#: answer is constrained to the schema instead of to prose.
STRUCTURED_OUTPUT_TOOL: Final = "emit_structured_output"
TOOL_DESCRIPTION: Final = (
    "Return the analysis or proposal as structured data. This is the only "
    "way to answer: never return code, shell commands or instructions."
)

#: Enough for a bounded proposal or analysis; the schema caps the text anyway.
MAX_OUTPUT_TOKENS: Final = 2_048

#: Explicit, because the default is easy to change by accident and a retrying
#: transport is exactly the storm this boundary exists to prevent.
NO_RETRIES: Final = 0

_TOOL_USE_BLOCK: Final = "tool_use"


class AiTransportError(RuntimeError):
    """The API could not be reached, or did not answer usably."""


class AiTimeoutError(AiTransportError):
    """The API did not answer inside the configured deadline."""


class AiUnavailableError(AiTransportError):
    """The API was unreachable, refused the request, or answered nonsense."""


@dataclass(frozen=True, slots=True)
class TransportResponse:
    """What came back, before anything has judged whether it is acceptable."""

    #: The structured-output block, or ``None`` when the model did not emit
    #: one. ``None`` is reported as it is; nothing is reconstructed from prose.
    payload: Mapping[str, Any] | None
    #: The whole response body, kept because the audit row stores what the
    #: model actually returned, accepted or not.
    body: Mapping[str, Any]
    input_tokens: int
    output_tokens: int


class Transport(Protocol):
    """How the client reaches a model. Implemented by tests with a stub."""

    def send(
        self,
        *,
        prompt: str,
        model_id: str,
        schema: Mapping[str, Any],
        timeout_seconds: float,
    ) -> TransportResponse:
        """Send one request and return what came back.

        Raises:
            AiTimeoutError: no answer inside ``timeout_seconds``.
            AiUnavailableError: any other transport-level failure.
        """
        ...  # pragma: no cover - a protocol has no body


def default_http_client() -> httpx.Client:
    """An HTTP client that never retries a request of its own accord."""
    return httpx.Client(transport=httpx.HTTPTransport(retries=NO_RETRIES))


class HttpClaudeTransport:
    """Talks to the Claude Messages API over HTTP, once per call."""

    def __init__(
        self,
        *,
        api_key: SecretStr,
        http_client: httpx.Client | None = None,
        base_url: str = CLAUDE_BASE_URL,
    ) -> None:
        self._api_key = api_key
        self._client = http_client if http_client is not None else default_http_client()
        self._url = f"{base_url}{MESSAGES_PATH}"

    def close(self) -> None:
        """Release the underlying connection pool."""
        self._client.close()

    def send(
        self,
        *,
        prompt: str,
        model_id: str,
        schema: Mapping[str, Any],
        timeout_seconds: float,
    ) -> TransportResponse:
        """Send one request. One: there is no retry anywhere in this method."""
        try:
            response = self._client.post(
                self._url,
                headers=self._headers(),
                json=_request_body(prompt, model_id, schema),
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as error:
            raise AiTimeoutError(
                f"the Claude API gave no answer within {timeout_seconds} seconds"
            ) from error
        except httpx.HTTPError as error:
            # The exception's own text can echo the URL and headers, so only
            # its type is reported.
            raise AiUnavailableError(
                f"the request to the Claude API failed: {type(error).__name__}"
            ) from error
        return _read_response(response)

    def _headers(self) -> dict[str, str]:
        return {
            API_KEY_HEADER: self._api_key.get_secret_value(),
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": JSON_CONTENT_TYPE,
        }


def build_claude_transport(api_key: SecretStr) -> HttpClaudeTransport:
    """The transport the application uses, with its own HTTP client."""
    return HttpClaudeTransport(api_key=api_key)


def _request_body(
    prompt: str, model_id: str, schema: Mapping[str, Any]
) -> dict[str, Any]:
    """The Messages API request, pinned to ``model_id`` and to one tool."""
    return {
        "model": model_id,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "messages": [{"role": "user", "content": prompt}],
        "tools": [
            {
                "name": STRUCTURED_OUTPUT_TOOL,
                "description": TOOL_DESCRIPTION,
                "input_schema": dict(schema),
            }
        ],
        "tool_choice": {"type": "tool", "name": STRUCTURED_OUTPUT_TOOL},
    }


def _read_response(response: httpx.Response) -> TransportResponse:
    """Turn an HTTP response into a transport answer, or refuse it."""
    if response.status_code != httpx.codes.OK:
        # The body is not quoted: an API error often echoes the request, and
        # the request carries the API key.
        raise AiUnavailableError(
            f"the Claude API answered HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError as error:
        raise AiUnavailableError(
            "the Claude API answered with a body that is not JSON"
        ) from error
    if not isinstance(body, Mapping):
        raise AiUnavailableError(
            f"the Claude API answered with a {type(body).__name__}, not an object"
        )
    usage = body.get("usage")
    return TransportResponse(
        payload=_structured_payload(body),
        body=body,
        input_tokens=_token_count(usage, "input_tokens"),
        output_tokens=_token_count(usage, "output_tokens"),
    )


def _structured_payload(body: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The forced tool call's input, or ``None`` when there is not one.

    Nothing is salvaged from prose. A model that answered in text answered
    outside the contract, and the client records that as a refusal rather
    than guessing what it meant.
    """
    content = body.get("content")
    if not isinstance(content, list):
        return None
    for block in content:
        if not isinstance(block, Mapping):
            continue
        if block.get("type") != _TOOL_USE_BLOCK:
            continue
        if block.get("name") != STRUCTURED_OUTPUT_TOOL:
            continue
        candidate = block.get("input")
        if isinstance(candidate, Mapping):
            return candidate
    return None


def _token_count(usage: Any, key: str) -> int:
    """A usage count, or zero when the API did not report a usable one."""
    if not isinstance(usage, Mapping):
        return 0
    value = usage.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value
