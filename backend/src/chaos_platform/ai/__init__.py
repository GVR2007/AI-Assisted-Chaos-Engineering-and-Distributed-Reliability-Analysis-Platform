"""AI assistance, behind a boundary the rest of the platform can rely on.

Design section 2: AI proposes structured experiments only; a deterministic
controller validates and executes. Nothing in this package runs a command,
and nothing outside it may use a model answer that
:func:`~chaos_platform.ai.boundary.validate_response` has not accepted.

The split:

* :mod:`schema` -- the only shapes an answer may take.
* :mod:`text_guard` -- deterministic detection of code and shell commands.
* :mod:`boundary` -- the validator. Refuses; never repairs. Asks
  :mod:`chaos_platform.faults` about every action.
* :mod:`transport` -- one HTTP request, no retries, no leaked key.
* :mod:`client` -- pins the model, applies the deadline, and turns a refusal
  or a failure into a result the caller can proceed past.
* :mod:`audit` -- persists prompt, response and decision for every call.
"""

from .audit import record_ai_call, run_ai_call
from .boundary import (
    ActionNotPermittedError,
    BoundaryViolation,
    ForbiddenContentError,
    MalformedResponseError,
    ResolvedFault,
    ValidatedResponse,
    validate_response,
)
from .client import AiCallResult, AiClient, build_ai_client
from .schema import (
    AnalysisFinding,
    ExperimentProposal,
    ProposedFault,
    RunAnalysis,
    StructuredOutput,
    json_schema_for,
    schema_for,
)
from .transport import (
    AiTimeoutError,
    AiTransportError,
    AiUnavailableError,
    HttpClaudeTransport,
    Transport,
    TransportResponse,
    build_claude_transport,
)

__all__ = [
    "ActionNotPermittedError",
    "AiCallResult",
    "AiClient",
    "AiTimeoutError",
    "AiTransportError",
    "AiUnavailableError",
    "AnalysisFinding",
    "BoundaryViolation",
    "ExperimentProposal",
    "ForbiddenContentError",
    "HttpClaudeTransport",
    "MalformedResponseError",
    "ProposedFault",
    "ResolvedFault",
    "RunAnalysis",
    "StructuredOutput",
    "Transport",
    "TransportResponse",
    "ValidatedResponse",
    "build_ai_client",
    "build_claude_transport",
    "json_schema_for",
    "record_ai_call",
    "run_ai_call",
    "schema_for",
    "validate_response",
]
