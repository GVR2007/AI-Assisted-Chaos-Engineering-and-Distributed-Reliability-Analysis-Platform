"""The AI client: pinned, bounded, and never the reason a run stops.

Design section 11 is the whole specification for this module. AI analysis is
optional and stored per run; if the API is slow or errors, the run still
completes with its analysis marked unavailable; nothing in the critical path
waits on it; the model version is pinned in settings.

So :meth:`AiClient.call` has one rule that shapes everything else: **it does
not raise for anything the model or the network did.** A timeout, an
unreachable API, a refused answer -- each comes back as an
:class:`AiCallResult` carrying the outcome and the reason, and the caller
reaches its next line either way. The only exception it raises is for a
programming error in the caller, such as an empty prompt, which no amount of
graceful degradation should hide.

The boundary still raises: :func:`chaos_platform.ai.boundary.validate_response`
refuses with an exception, and this module is the one place that converts
that refusal into a recorded, logged outcome. Nothing else is allowed to
catch a :class:`BoundaryViolation`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Final, Mapping

from ..db.enums import AiOutcome, AiPurpose
from ..settings import Settings
from .boundary import BoundaryViolation, ValidatedResponse, validate_response
from .schema import json_schema_for
from .transport import (
    AiTimeoutError,
    AiTransportError,
    Transport,
    TransportResponse,
    build_claude_transport,
)

LOGGER: Final = logging.getLogger(__name__)

MILLISECONDS_PER_SECOND: Final = 1_000

NO_STRUCTURED_OUTPUT_REASON: Final = (
    "the model returned no structured output block; it answered outside the"
    " schema the request constrained it to"
)


@dataclass(frozen=True, slots=True)
class AiCallResult:
    """One call to the model and what the boundary decided about it.

    ``value`` is populated only when ``outcome`` is
    :attr:`AiOutcome.ACCEPTED`. ``raw_response`` is populated whenever the API
    answered at all, accepted or refused, because the audit row stores what
    came back; it is never the path by which a refused answer is used.
    """

    purpose: AiPurpose
    outcome: AiOutcome
    model_id: str
    prompt: str
    raw_response: Mapping[str, Any] | None
    value: ValidatedResponse | None
    failure_reason: str | None
    latency_ms: int
    input_tokens: int
    output_tokens: int

    @property
    def is_accepted(self) -> bool:
        """Whether the caller may use :attr:`value`."""
        return self.outcome is AiOutcome.ACCEPTED


class AiClient:
    """Calls one pinned model, through one transport, with one deadline."""

    def __init__(
        self,
        *,
        transport: Transport,
        model_id: str,
        timeout_seconds: float,
    ) -> None:
        if not model_id.strip():
            raise ValueError("model_id must name a pinned model")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._transport = transport
        self._model_id = model_id
        self._timeout_seconds = timeout_seconds

    @property
    def model_id(self) -> str:
        """The pinned model id recorded on every call this client makes."""
        return self._model_id

    @property
    def timeout_seconds(self) -> float:
        """The deadline after which a call gives up, without retrying."""
        return self._timeout_seconds

    def call(self, *, purpose: AiPurpose, prompt: str) -> AiCallResult:
        """Ask the model once and return what the boundary decided.

        Never raises for a transport failure or a refused answer: both come
        back as a result the caller can proceed past.

        Raises:
            ValueError: the prompt is blank, which is a caller bug rather
                than a model failure.
        """
        if not prompt.strip():
            raise ValueError("prompt must not be blank")
        started = time.monotonic()
        try:
            response = self._send(purpose, prompt)
        except AiTransportError as error:
            return self._unavailable(purpose, prompt, started, error)

        elapsed = _elapsed_ms(started)
        if response.payload is None:
            return self._refused(
                purpose, prompt, response, elapsed, NO_STRUCTURED_OUTPUT_REASON
            )
        try:
            validated = validate_response(purpose, response.payload)
        except BoundaryViolation as violation:
            return self._refused(purpose, prompt, response, elapsed, violation.reason)
        LOGGER.info(
            "AI %s accepted from model %s in %dms",
            purpose.value,
            self._model_id,
            elapsed,
        )
        return self._result(
            purpose,
            prompt,
            AiOutcome.ACCEPTED,
            response=response,
            latency_ms=elapsed,
            value=validated,
            failure_reason=None,
        )

    def _send(self, purpose: AiPurpose, prompt: str) -> TransportResponse:
        """One request. There is no loop here and no caller adds one."""
        return self._transport.send(
            prompt=prompt,
            model_id=self._model_id,
            schema=json_schema_for(purpose),
            timeout_seconds=self._timeout_seconds,
        )

    def _unavailable(
        self,
        purpose: AiPurpose,
        prompt: str,
        started: float,
        error: AiTransportError,
    ) -> AiCallResult:
        """Record an API failure and let the caller carry on without analysis."""
        kind = "timed out" if isinstance(error, AiTimeoutError) else "was unavailable"
        reason = f"the Claude API {kind}: {error}"
        LOGGER.warning(
            "AI %s unavailable from model %s: %s; the run continues without it",
            purpose.value,
            self._model_id,
            reason,
        )
        return self._result(
            purpose,
            prompt,
            AiOutcome.UNAVAILABLE,
            response=None,
            latency_ms=_elapsed_ms(started),
            value=None,
            failure_reason=reason,
        )

    def _refused(
        self,
        purpose: AiPurpose,
        prompt: str,
        response: TransportResponse,
        latency_ms: int,
        reason: str,
    ) -> AiCallResult:
        """Record a boundary refusal, whole, with the reason it was refused."""
        LOGGER.warning(
            "AI %s REJECTED from model %s: %s",
            purpose.value,
            self._model_id,
            reason,
        )
        return self._result(
            purpose,
            prompt,
            AiOutcome.REJECTED,
            response=response,
            latency_ms=latency_ms,
            value=None,
            failure_reason=reason,
        )

    def _result(
        self,
        purpose: AiPurpose,
        prompt: str,
        outcome: AiOutcome,
        *,
        response: TransportResponse | None,
        latency_ms: int,
        value: ValidatedResponse | None,
        failure_reason: str | None,
    ) -> AiCallResult:
        return AiCallResult(
            purpose=purpose,
            outcome=outcome,
            model_id=self._model_id,
            prompt=prompt,
            raw_response=None if response is None else response.body,
            value=value,
            failure_reason=failure_reason,
            latency_ms=latency_ms,
            input_tokens=0 if response is None else response.input_tokens,
            output_tokens=0 if response is None else response.output_tokens,
        )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * MILLISECONDS_PER_SECOND)


def build_ai_client(
    settings: Settings, transport: Transport | None = None
) -> AiClient | None:
    """The configured client, or ``None`` when AI is switched off.

    AI stays off until a key is configured: an absent key disables the
    feature rather than half-configuring it, exactly as an absent viewer
    token mints no viewer role.
    """
    api_key = settings.claude_api_key
    if api_key is None:
        LOGGER.info(
            "AI analysis is disabled: no Claude API key is configured, so runs"
            " will report their analysis section as unavailable"
        )
        return None
    return AiClient(
        transport=transport if transport is not None else build_claude_transport(api_key),
        model_id=settings.claude_model_id,
        timeout_seconds=settings.claude_timeout_seconds,
    )
