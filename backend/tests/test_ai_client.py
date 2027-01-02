"""The client around the boundary: pinned, timed out, and never blocking.

Design section 11: nothing in the critical path waits on the API, the model
version is pinned in settings, and a slow or erroring API leaves the run
completing with its analysis marked unavailable.

So every failure here is a *returned value*, not an exception: a caller that
writes ``result = client.call(...)`` can always reach the next line. The
boundary still raises -- that is :mod:`test_ai_boundary` -- and this module
asserts the client turns that raise into a logged, recorded refusal.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping

import pytest

from chaos_platform.ai.client import (
    AiClient,
    AiCallResult,
    build_ai_client,
)
from chaos_platform.ai.transport import (
    AiTimeoutError,
    AiUnavailableError,
    TransportResponse,
)
from chaos_platform.db.enums import AiOutcome, AiPurpose, FaultKind
from chaos_platform.settings import load_settings

PINNED_MODEL = "claude-pinned-for-this-test"
TIMEOUT_SECONDS = 4.5
PROMPT = "Summarise the evidence for run 1."

CLEAN_ANALYSIS: Mapping[str, Any] = {
    "summary": "Gateway error rate rose while orders was delayed.",
    "findings": [
        {
            "statement": "Gateway 5xx rose from 0.1 to 4.2 percent.",
            "evidence": "prometheus:gateway_error_rate:fault-window",
        }
    ],
}

COMMAND_BEARING_ANALYSIS: Mapping[str, Any] = {
    "summary": "Recover with: docker restart demo-orders",
    "findings": [],
}


@dataclass
class RecordingTransport:
    """A transport that answers from a script and counts its calls.

    It never touches the network, so the suite needs no key and no socket.
    """

    response: TransportResponse | None = None
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def send(
        self,
        *,
        prompt: str,
        model_id: str,
        schema: Mapping[str, Any],
        timeout_seconds: float,
    ) -> TransportResponse:
        self.calls.append(
            {
                "prompt": prompt,
                "model_id": model_id,
                "schema": schema,
                "timeout_seconds": timeout_seconds,
            }
        )
        if self.error is not None:
            raise self.error
        assert self.response is not None, "the test scripted neither answer nor error"
        return self.response


def answering(payload: Mapping[str, Any] | None) -> RecordingTransport:
    """A transport that returns ``payload`` as the structured output block."""
    return RecordingTransport(
        response=TransportResponse(
            payload=payload,
            body={"content": [{"type": "tool_use", "input": payload}]},
            input_tokens=820,
            output_tokens=140,
        )
    )


def client_with(transport: RecordingTransport) -> AiClient:
    return AiClient(
        transport=transport,
        model_id=PINNED_MODEL,
        timeout_seconds=TIMEOUT_SECONDS,
    )


# --- A timed-out call returns a failure the caller can proceed past --------


def test_a_timed_out_call_returns_a_failure_rather_than_raising() -> None:
    # Arrange
    transport = RecordingTransport(error=AiTimeoutError("timed out after 4.5s"))
    client = client_with(transport)

    # Act - no pytest.raises: the point is that this line is reached.
    result = client.call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)
    proceeded = "the caller carried on"

    # Assert
    assert isinstance(result, AiCallResult)
    assert result.outcome is AiOutcome.UNAVAILABLE
    assert result.is_accepted is False
    assert result.value is None
    assert "timed out" in result.failure_reason
    assert proceeded == "the caller carried on"


def test_a_timed_out_call_is_not_retried() -> None:
    """No retry storm: one timeout is one request, never a burst."""
    # Arrange
    transport = RecordingTransport(error=AiTimeoutError("timed out after 4.5s"))

    # Act
    client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert len(transport.calls) == 1


def test_a_timed_out_call_is_logged_with_the_deadline_it_passed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    transport = RecordingTransport(error=AiTimeoutError("timed out after 4.5s"))

    # Act
    with caplog.at_level(logging.WARNING, logger="chaos_platform.ai.client"):
        client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert any("timed out" in record.getMessage() for record in caplog.records)


def test_an_unreachable_api_returns_a_failure_rather_than_raising() -> None:
    # Arrange
    transport = RecordingTransport(error=AiUnavailableError("connection refused"))

    # Act
    result = client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert result.outcome is AiOutcome.UNAVAILABLE
    assert "connection refused" in result.failure_reason
    assert len(transport.calls) == 1


# --- A rejected response ----------------------------------------------------


def test_a_response_carrying_a_command_is_rejected_and_its_reason_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    transport = answering(COMMAND_BEARING_ANALYSIS)

    # Act
    with caplog.at_level(logging.WARNING, logger="chaos_platform.ai.client"):
        result = client_with(transport).call(
            purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT
        )

    # Assert - the reason is on the result AND in the log, because the
    # acceptance asks for both.
    assert result.outcome is AiOutcome.REJECTED
    assert result.value is None
    assert "summary" in result.failure_reason
    logged = [record.getMessage() for record in caplog.records]
    assert any(result.failure_reason in message for message in logged)


def test_a_rejected_response_keeps_its_raw_body_for_audit_but_yields_no_value() -> None:
    """Rejected outright, not sanitised: the body is evidence, never output."""
    # Arrange
    transport = answering(COMMAND_BEARING_ANALYSIS)

    # Act
    result = client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert result.value is None
    assert result.raw_response is not None
    assert "docker restart" in str(result.raw_response)


def test_a_response_with_no_structured_output_block_is_rejected() -> None:
    # Arrange - the model answered in prose instead of calling the tool.
    transport = answering(None)

    # Act
    result = client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert result.outcome is AiOutcome.REJECTED
    assert "structured" in result.failure_reason


def test_an_unknown_action_in_a_proposal_is_rejected_by_the_client() -> None:
    # Arrange
    transport = answering(
        {
            "title": "Drop the database",
            "rationale": "It would certainly cause an outage.",
            "target_service": "demo-orders",
            "faults": [
                {"action": "delete_database", "severity": 1, "parameters": {}}
            ],
        }
    )

    # Act
    result = client_with(transport).call(
        purpose=AiPurpose.EXPERIMENT_PROPOSAL, prompt=PROMPT
    )

    # Assert
    assert result.outcome is AiOutcome.REJECTED
    assert "delete_database" in result.failure_reason


# --- The pinned model id ----------------------------------------------------


@pytest.mark.parametrize(
    ("transport", "expected"),
    [
        pytest.param(answering(CLEAN_ANALYSIS), AiOutcome.ACCEPTED, id="accepted"),
        pytest.param(
            answering(COMMAND_BEARING_ANALYSIS), AiOutcome.REJECTED, id="rejected"
        ),
        pytest.param(
            RecordingTransport(error=AiTimeoutError("timed out after 4.5s")),
            AiOutcome.UNAVAILABLE,
            id="timed-out",
        ),
    ],
)
def test_the_pinned_model_id_is_recorded_on_every_call(
    transport: RecordingTransport, expected: AiOutcome
) -> None:
    # Act
    result = client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert result.outcome is expected
    assert result.model_id == PINNED_MODEL


def test_the_pinned_model_id_and_timeout_are_what_the_transport_is_asked_for() -> None:
    # Arrange
    transport = answering(CLEAN_ANALYSIS)

    # Act
    client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert transport.calls[0]["model_id"] == PINNED_MODEL
    assert transport.calls[0]["timeout_seconds"] == TIMEOUT_SECONDS


def test_the_schema_sent_to_the_transport_forbids_unknown_fields() -> None:
    """Schema-constrained output: the request asks for the same shape the
    validator will enforce, so a refusal is the model's fault, not a surprise."""
    # Arrange
    transport = answering(CLEAN_ANALYSIS)

    # Act
    client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    schema = transport.calls[0]["schema"]
    assert schema["additionalProperties"] is False
    assert "summary" in schema["properties"]


# --- The accepted path ------------------------------------------------------


def test_an_accepted_call_carries_the_validated_value_and_its_usage() -> None:
    # Arrange
    transport = answering(CLEAN_ANALYSIS)

    # Act
    result = client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT)

    # Assert
    assert result.outcome is AiOutcome.ACCEPTED
    assert result.is_accepted is True
    assert result.failure_reason is None
    assert result.value is not None
    assert result.value.value.summary.startswith("Gateway error rate rose")
    assert result.input_tokens == 820
    assert result.output_tokens == 140
    assert result.latency_ms >= 0


def test_an_accepted_proposal_exposes_the_registry_resolved_parameters() -> None:
    # Arrange
    transport = answering(
        {
            "title": "Latency on orders",
            "rationale": "The gateway has no fallback, so delay should show.",
            "target_service": "demo-orders",
            "faults": [
                {
                    "action": FaultKind.NETWORK_LATENCY.value,
                    "severity": 2,
                    "parameters": {},
                }
            ],
        }
    )

    # Act
    result = client_with(transport).call(
        purpose=AiPurpose.EXPERIMENT_PROPOSAL, prompt=PROMPT
    )

    # Assert
    assert result.value is not None
    assert result.value.faults[0].action is FaultKind.NETWORK_LATENCY
    assert result.value.faults[0].parameters == {"latency_ms": 150}


def test_the_prompt_is_carried_on_the_result_so_it_can_be_audited() -> None:
    # Act
    result = client_with(answering(CLEAN_ANALYSIS)).call(
        purpose=AiPurpose.RUN_ANALYSIS, prompt=PROMPT
    )

    # Assert
    assert result.prompt == PROMPT
    assert result.purpose is AiPurpose.RUN_ANALYSIS


def test_a_blank_prompt_is_refused_before_the_api_is_called() -> None:
    # Arrange
    transport = answering(CLEAN_ANALYSIS)

    # Act / Assert - a programming error, not a model failure, so it raises.
    with pytest.raises(ValueError, match="prompt"):
        client_with(transport).call(purpose=AiPurpose.RUN_ANALYSIS, prompt="  ")
    assert transport.calls == []


# --- Construction from settings --------------------------------------------


@pytest.mark.parametrize(
    ("model_id", "timeout_seconds", "expected"),
    [
        pytest.param("   ", TIMEOUT_SECONDS, "model_id", id="blank-model"),
        pytest.param(PINNED_MODEL, 0.0, "timeout", id="zero-timeout"),
        pytest.param(PINNED_MODEL, -1.0, "timeout", id="negative-timeout"),
    ],
)
def test_a_client_without_a_pinned_model_or_a_deadline_is_refused(
    model_id: str, timeout_seconds: float, expected: str
) -> None:
    """Construction is the last place these can be caught. A blank model id
    would be recorded on every audit row, and a zero deadline would make
    every call fail before it was sent."""
    # Act / Assert
    with pytest.raises(ValueError, match=expected):
        AiClient(
            transport=answering(CLEAN_ANALYSIS),
            model_id=model_id,
            timeout_seconds=timeout_seconds,
        )


def test_no_client_is_built_when_no_api_key_is_configured() -> None:
    # Arrange - the baseline test environment leaves the key unset.
    settings = load_settings()

    # Act
    built = build_ai_client(settings)

    # Assert - AI stays off rather than half-configured.
    assert settings.is_ai_analysis_enabled is False
    assert built is None


def test_a_client_built_from_settings_takes_the_pinned_model_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_CLAUDE_API_KEY", "unmistakable-fake-claude-key")
    monkeypatch.setenv("CHAOS_CLAUDE_MODEL_ID", "claude-pinned-0000")
    monkeypatch.setenv("CHAOS_CLAUDE_TIMEOUT_SECONDS", "7.5")
    settings = load_settings()
    transport = answering(CLEAN_ANALYSIS)

    # Act
    built = build_ai_client(settings, transport=transport)

    # Assert
    assert built is not None
    assert built.model_id == "claude-pinned-0000"
    assert built.timeout_seconds == 7.5
