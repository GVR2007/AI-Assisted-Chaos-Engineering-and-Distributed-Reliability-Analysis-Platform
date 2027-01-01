"""Measurable reliability assertions, and the predicates they compile to.

A hypothesis is only useful if it can be decided from telemetry. This package
keeps the two halves together: :mod:`schema` refuses an assertion that names
no measurable quantity, and :mod:`predicates` turns an accepted one into a
callable that reads a measurement and returns a verdict.
"""

from .predicates import (
    Evaluation,
    Measurement,
    Predicate,
    compile_predicate,
)
from .schema import (
    HypothesisSpec,
    HypothesisSpecError,
    metric_domain,
)

__all__ = [
    "Evaluation",
    "HypothesisSpec",
    "HypothesisSpecError",
    "Measurement",
    "Predicate",
    "compile_predicate",
    "metric_domain",
]
