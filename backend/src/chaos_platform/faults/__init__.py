"""The fault action allowlist: the only source of actions this system runs.

:mod:`catalog` declares what may be done and how far, as data. :mod:`registry`
answers lookups against it and makes the refusals. Nothing in this package
executes anything.
"""

from .catalog import (
    CATALOG,
    MAXIMUM_SEVERITY,
    MINIMUM_SEVERITY,
    SEVERITY_RANGE,
    ActionSpec,
    ParameterSpec,
)
from .registry import (
    FaultNotPermittedError,
    MissingParameterError,
    ParameterOutOfBoundsError,
    ParameterTypeError,
    SeverityNotSupportedError,
    UnknownActionError,
    UnknownParameterError,
    action_for,
    permitted_actions,
    resolve,
    severity_parameters,
    validate_parameters,
)

__all__ = [
    "CATALOG",
    "MAXIMUM_SEVERITY",
    "MINIMUM_SEVERITY",
    "SEVERITY_RANGE",
    "ActionSpec",
    "FaultNotPermittedError",
    "MissingParameterError",
    "ParameterOutOfBoundsError",
    "ParameterSpec",
    "ParameterTypeError",
    "SeverityNotSupportedError",
    "UnknownActionError",
    "UnknownParameterError",
    "action_for",
    "permitted_actions",
    "resolve",
    "severity_parameters",
    "validate_parameters",
]
