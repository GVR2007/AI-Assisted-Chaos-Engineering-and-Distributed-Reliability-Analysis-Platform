"""The hard boundary. Nothing the model returns gets past this unchecked.

Design section 2: AI proposes structured experiments only; a deterministic
controller validates and executes. Section 11: validated against the
allowlist registry **before anything is stored or executed**. Section 5 names
this validator and its regression suite as work that must never be thinned.

The contract, in three sentences:

1. :func:`validate_response` either returns a value that has passed every
   check, or raises. There is no third outcome, no partial result and no
   "accepted with warnings".
2. A refusal is a refusal. Nothing here edits a payload to make it
   acceptable: a proposal with one forbidden field is refused whole, exactly
   as a proposal naming an unknown action is.
3. What is permitted is :mod:`chaos_platform.faults`'s answer. This module
   holds no list of actions, no severity scale and no parameter bounds. Issue
   #18 in this repository was a component that kept its own copy of the
   severity scale and drifted from the registry; the registry is asked here
   precisely so that cannot happen again.

Every refusal carries a ``reason``: a sentence naming the field and what was
wrong with it. The caller logs it and persists it, so an operator reading the
audit row learns why, not merely that.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Mapping

from pydantic import ValidationError

from ..db.enums import AiPurpose, FaultKind
from ..faults import FaultNotPermittedError, action_for, resolve
from .schema import ExperimentProposal, StructuredOutput, schema_for
from .text_guard import find_forbidden

#: How many pydantic complaints appear in a reason before it is truncated. A
#: malformed payload can produce dozens, and an unbounded reason would be
#: written into the audit row.
MAX_REPORTED_PROBLEMS: Final = 5


class BoundaryViolation(ValueError):
    """The model's answer was refused. Base of every refusal here.

    ``reason`` is the message, exposed as an attribute so a caller can record
    it without re-deriving it from the exception's text.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MalformedResponseError(BoundaryViolation):
    """The answer did not have the shape the request constrained it to."""


class ForbiddenContentError(BoundaryViolation):
    """The answer carried code, a shell command or another executable form."""


class ActionNotPermittedError(BoundaryViolation):
    """The answer named an action, severity or parameter the registry refuses."""


@dataclass(frozen=True, slots=True)
class ResolvedFault:
    """One proposed fault, as the registry resolved it.

    ``parameters`` is the registry's answer, not the model's text: a caller
    executing this executes what the catalog documents.
    """

    action: FaultKind
    severity: int
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ValidatedResponse:
    """A model answer that passed every check."""

    purpose: AiPurpose
    value: StructuredOutput
    #: Empty for an analysis, which proposes no action at all.
    faults: tuple[ResolvedFault, ...]


def validate_response(purpose: AiPurpose, payload: object) -> ValidatedResponse:
    """Check ``payload`` completely, or refuse it.

    The order is deliberate. The text scan runs on the raw payload, before
    parsing, so a command hiding in a field the schema would have discarded
    is still reported as what it is. Parsing then enforces the shape, and the
    registry has the last word on any action named.

    Raises:
        MalformedResponseError: the payload is not an object, or not the
            shape ``purpose`` constrains the answer to.
        ForbiddenContentError: some field carries code or a shell command.
        ActionNotPermittedError: an action, severity or parameter is outside
            the fault allowlist registry.
    """
    mapping = _require_object(payload)
    _refuse_forbidden_content(mapping)
    value = _parse(purpose, mapping)
    return ValidatedResponse(
        purpose=purpose, value=value, faults=_resolve_faults(value)
    )


def _require_object(payload: object) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise MalformedResponseError(
            "the response is not a JSON object but a"
            f" {type(payload).__name__}; structured output is required"
        )
    return payload


def _refuse_forbidden_content(payload: Mapping[str, Any]) -> None:
    """Refuse the whole payload when any part of it carries executable text."""
    found = find_forbidden(payload)
    if found is not None:
        raise ForbiddenContentError(
            f"the response was refused because {found.describe()};"
            " AI output never carries code or commands"
        )


def _parse(purpose: AiPurpose, payload: Mapping[str, Any]) -> StructuredOutput:
    try:
        return schema_for(purpose).model_validate(payload)
    except ValidationError as error:
        raise MalformedResponseError(
            f"the response does not match the {purpose.value} schema:"
            f" {_explain(error)}"
        ) from error


def _explain(error: ValidationError) -> str:
    """Render pydantic's complaints as "field: reason", bounded in length."""
    problems = [
        f"{_location(item['loc'])}: {item['msg']}" for item in error.errors()
    ]
    shown = "; ".join(problems[:MAX_REPORTED_PROBLEMS])
    remaining = len(problems) - MAX_REPORTED_PROBLEMS
    return f"{shown} (and {remaining} more)" if remaining > 0 else shown


def _location(location: tuple[int | str, ...]) -> str:
    """Render a pydantic error location as a field path: ``faults[0].action``."""
    rendered = ""
    for part in location:
        if isinstance(part, int):
            rendered += f"[{part}]"
        else:
            rendered += f".{part}" if rendered else str(part)
    return rendered or "the response"


def _resolve_faults(value: StructuredOutput) -> tuple[ResolvedFault, ...]:
    """Ask the registry about every proposed fault, or refuse the proposal."""
    if not isinstance(value, ExperimentProposal):
        return ()
    return tuple(
        _resolve_one(index, fault.action, fault.severity, fault.parameters)
        for index, fault in enumerate(value.faults)
    )


def _resolve_one(
    index: int, action: str, severity: int, parameters: Mapping[str, Any]
) -> ResolvedFault:
    try:
        spec = action_for(action)
        resolved = resolve(spec.kind, severity, parameters)
    except FaultNotPermittedError as error:
        raise ActionNotPermittedError(
            f"faults[{index}] is outside the fault allowlist: {error}"
        ) from error
    return ResolvedFault(
        action=spec.kind,
        severity=severity,
        parameters=MappingProxyType(resolved),
    )
