"""Lookup against the allowlist, and the refusals it exists to make.

Every refusal is its own exception type. A caller that wants to record *why*
an action was refused in the safety-event log needs to tell "not in the
catalog" from "outside its bounds", and an operator reading the message needs
to be told which parameter and what the limit was.

Nothing here executes anything. The registry answers two questions -- is this
action permitted, and with what parameters -- and the adapters act on the
answer.
"""

from __future__ import annotations

import logging
from typing import Any, Final, Mapping

from ..db.enums import FaultKind
from .catalog import (
    CATALOG,
    SEVERITY_RANGE,
    ActionSpec,
    ParameterSpec,
)

LOGGER: Final = logging.getLogger(__name__)


class FaultNotPermittedError(ValueError):
    """The requested fault action is refused. Base of every refusal here."""


class UnknownActionError(FaultNotPermittedError):
    """The action is not in the catalog, so it is not executable."""


class SeverityNotSupportedError(FaultNotPermittedError):
    """This adapter does not document that severity level."""


class UnknownParameterError(FaultNotPermittedError):
    """A parameter the adapter does not accept was supplied."""


class MissingParameterError(FaultNotPermittedError):
    """A parameter the adapter requires was not supplied."""


class ParameterTypeError(FaultNotPermittedError):
    """A parameter was supplied with the wrong type."""


class ParameterOutOfBoundsError(FaultNotPermittedError):
    """A parameter was supplied outside its declared bounds."""


def permitted_actions() -> tuple[FaultKind, ...]:
    """Every action the system will execute, in a stable order."""
    return tuple(sorted(CATALOG, key=lambda kind: kind.value))


def action_for(kind: FaultKind | str) -> ActionSpec:
    """The catalog entry for ``kind``.

    Accepts the enum or its stored string, because a persisted row and an API
    payload both arrive as text.

    Raises:
        UnknownActionError: when the action is not in the catalog.
    """
    try:
        resolved = FaultKind(kind)
    except ValueError as error:
        raise UnknownActionError(
            f"{kind!r} is not a known fault action; permitted actions are"
            f" {', '.join(one.value for one in permitted_actions())}"
        ) from error
    try:
        return CATALOG[resolved]
    except KeyError as error:  # pragma: no cover - CATALOG covers the enum
        raise UnknownActionError(
            f"{resolved.value} is a known kind but is not in the catalog"
        ) from error


def severity_parameters(kind: FaultKind | str, severity: int) -> dict[str, Any]:
    """The parameters design section 8 documents for ``severity``.

    Raises:
        SeverityNotSupportedError: when the level is outside 1-5, or is one
            this adapter does not document. Both are refusals rather than a
            nearest-neighbour guess: this is an allowlist, so silence is no.
    """
    action = action_for(kind)
    if severity not in SEVERITY_RANGE:
        raise SeverityNotSupportedError(
            f"severity {severity} is outside the scale"
            f" {SEVERITY_RANGE.start}-{SEVERITY_RANGE.stop - 1}"
        )
    try:
        documented = action.severity_parameters[severity]
    except KeyError as error:
        supported = ", ".join(str(one) for one in action.supported_severities)
        raise SeverityNotSupportedError(
            f"{action.kind.value} is not defined at severity {severity};"
            f" it supports {supported}"
        ) from error
    return dict(documented)


def _check_one(parameter: ParameterSpec, value: Any) -> Any:
    """Check a single parameter against its declared type and bounds."""
    if parameter.kind is int and isinstance(value, bool):
        # bool is an int in Python, and True would pass a 1-100 bound.
        raise ParameterTypeError(
            f"{parameter.name} must be {parameter.kind.__name__},"
            f" not a boolean"
        )
    if not isinstance(value, parameter.kind):
        raise ParameterTypeError(
            f"{parameter.name} must be {parameter.kind.__name__},"
            f" not {type(value).__name__}"
        )
    if parameter.choices is not None:
        if value not in parameter.choices:
            raise ParameterOutOfBoundsError(
                f"{parameter.name} must be {parameter.describe_bounds()},"
                f" not {value!r}"
            )
        return value
    if parameter.minimum is not None and value < parameter.minimum:
        raise ParameterOutOfBoundsError(
            f"{parameter.name} is {value} {parameter.unit}; the permitted"
            f" range is {parameter.describe_bounds()}"
        )
    if parameter.maximum is not None and value > parameter.maximum:
        raise ParameterOutOfBoundsError(
            f"{parameter.name} is {value} {parameter.unit}; the permitted"
            f" range is {parameter.describe_bounds()}"
        )
    return value


def validate_parameters(
    kind: FaultKind | str, parameters: Mapping[str, Any]
) -> dict[str, Any]:
    """Check ``parameters`` against the catalog and return them.

    Every declared parameter must be present and in bounds, and no parameter
    the adapter does not declare may be supplied -- an unrecognised key would
    otherwise be handed to an adapter that might act on it.
    """
    action = action_for(kind)
    unknown = set(parameters) - action.parameter_names
    if unknown:
        raise UnknownParameterError(
            f"{action.kind.value} does not accept"
            f" {', '.join(sorted(unknown))}; it accepts"
            f" {', '.join(sorted(action.parameter_names))}"
        )
    checked: dict[str, Any] = {}
    for parameter in action.parameters:
        if parameter.name not in parameters:
            raise MissingParameterError(
                f"{action.kind.value} requires {parameter.name}"
                f" ({parameter.describe_bounds()})"
            )
        checked[parameter.name] = _check_one(parameter, parameters[parameter.name])
    return checked


def resolve(
    kind: FaultKind | str,
    severity: int,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The parameters to execute ``kind`` at ``severity``.

    ``overrides`` lets a caller narrow a documented value -- a shorter delay
    than the level's default, say -- and is checked against the same bounds.
    It cannot introduce a parameter the adapter does not declare, and the
    result is validated as a whole, so an override can never produce a
    combination the catalog would refuse outright.
    """
    resolved = severity_parameters(kind, severity)
    if overrides:
        action = action_for(kind)
        unknown = set(overrides) - action.parameter_names
        if unknown:
            raise UnknownParameterError(
                f"{action.kind.value} does not accept"
                f" {', '.join(sorted(unknown))}"
            )
        resolved.update(overrides)
        LOGGER.info(
            "severity %d parameters for %s overridden: %s",
            severity,
            action.kind.value,
            ", ".join(sorted(overrides)),
        )
    return validate_parameters(kind, resolved)
