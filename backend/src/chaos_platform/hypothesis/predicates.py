"""Compiling an accepted assertion into something that decides a run.

A predicate takes one :class:`Measurement` and returns an :class:`Evaluation`.
It is deliberately a pure function of the measurement: the query that produced
the number belongs to the telemetry readers, and keeping the decision separate
is what lets every branch of it be tested without a Prometheus.

Two rules the design fixes, applied here rather than at each call site:

* **The significance floor (section 8, F11).** "A window needs at least 100
  requests or the verdict is ``inconclusive``, never ``satisfied``." Below the
  floor this returns ``INCONCLUSIVE`` whichever way the comparison went: with
  too few requests the comparison is not evidence, and reporting ``VIOLATED``
  from it would be as unfounded as reporting ``SATISFIED``.
* **The floor counts requests.** A recovery-time bound is one duration, not a
  population, so it is not request-based and the floor does not apply. The
  design does not say this in so many words; applying the floor to it would
  make every recovery-time assertion permanently inconclusive, which cannot
  be the intent. Recorded in ``MetricDomain.request_based``.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from ..db.enums import ComparisonOperator, Verdict
from .schema import HypothesisSpec, metric_domain

#: Design section 8 (F11).
SIGNIFICANCE_FLOOR_REQUESTS: Final = 100


class MeasurementError(ValueError):
    """A measurement could not be read as a quantity."""


@dataclass(frozen=True, slots=True)
class Measurement:
    """One reading of the quantity a hypothesis asserts about.

    ``sample_count`` is the number of requests the window covered. It is what
    the significance floor is measured against, so a reader that cannot
    supply it must say so rather than pass zero.
    """

    value: float
    sample_count: int
    window_seconds: int

    def __post_init__(self) -> None:
        if math.isnan(self.value):
            raise MeasurementError("a measurement of NaN is not a quantity")
        if self.sample_count < 0:
            raise MeasurementError("sample_count cannot be negative")
        if self.window_seconds <= 0:
            raise MeasurementError("window_seconds must be positive")


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The verdict, and enough context to explain it in a report."""

    verdict: Verdict
    spec: HypothesisSpec
    measurement: Measurement
    reason: str

    @property
    def holds(self) -> bool:
        return self.verdict is Verdict.SATISFIED


Predicate = Callable[[Measurement], Evaluation]

#: One comparison per operator, so adding an operator to the enum without
#: teaching this module about it fails loudly at compile time.
_COMPARISONS: Final[dict[ComparisonOperator, Callable[[float, float], bool]]] = {
    ComparisonOperator.LESS_THAN: lambda measured, threshold: measured < threshold,
    ComparisonOperator.LESS_OR_EQUAL: lambda measured, threshold: measured <= threshold,
    ComparisonOperator.GREATER_THAN: lambda measured, threshold: measured > threshold,
    ComparisonOperator.GREATER_OR_EQUAL: lambda measured, threshold: measured >= threshold,
}

_OPERATOR_WORDS: Final[dict[ComparisonOperator, str]] = {
    ComparisonOperator.LESS_THAN: "below",
    ComparisonOperator.LESS_OR_EQUAL: "at most",
    ComparisonOperator.GREATER_THAN: "above",
    ComparisonOperator.GREATER_OR_EQUAL: "at least",
}


class UnsupportedComparisonError(ValueError):
    """The enum grew an operator this module cannot evaluate."""


def describe(spec: HypothesisSpec) -> str:
    """The assertion in words, for a report or a failure message."""
    scope = spec.target_service or "the system"
    return (
        f"{scope}: {spec.metric.value} {_OPERATOR_WORDS[spec.comparison]}"
        f" {spec.threshold} {spec.unit} over {spec.window_seconds}s"
    )


def compile_predicate(spec: HypothesisSpec) -> Predicate:
    """Turn a validated assertion into the function that decides it.

    Raises:
        UnsupportedComparisonError: if the operator has no implementation.
            Raised at compile time, not when a run is already in flight.
    """
    try:
        compare = _COMPARISONS[spec.comparison]
    except KeyError as error:  # pragma: no cover - guarded by the enum
        raise UnsupportedComparisonError(
            f"no comparison implemented for {spec.comparison!r}"
        ) from error

    applies_floor = metric_domain(spec.metric).request_based
    wording = describe(spec)

    def predicate(measurement: Measurement) -> Evaluation:
        if applies_floor and measurement.sample_count < SIGNIFICANCE_FLOOR_REQUESTS:
            return Evaluation(
                verdict=Verdict.INCONCLUSIVE,
                spec=spec,
                measurement=measurement,
                reason=(
                    f"{measurement.sample_count} requests in the window is"
                    f" below the significance floor of"
                    f" {SIGNIFICANCE_FLOOR_REQUESTS}, so {wording} cannot be"
                    " decided"
                ),
            )
        satisfied = compare(measurement.value, spec.threshold)
        return Evaluation(
            verdict=Verdict.SATISFIED if satisfied else Verdict.VIOLATED,
            spec=spec,
            measurement=measurement,
            reason=(
                f"measured {measurement.value} {spec.unit};"
                f" asserted {wording}"
            ),
        )

    return predicate
