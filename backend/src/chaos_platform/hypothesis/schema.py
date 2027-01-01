"""The shape of a measurable reliability assertion.

A hypothesis that cannot be decided from telemetry is worse than no
hypothesis: a run would finish and report a verdict nothing supports. So the
schema's job is to refuse one before it is stored, and the refusals are
specific rather than a single "invalid" -- an operator has to be able to see
which part of the assertion was not measurable.

Three things make an assertion measurable, and each is checked here:

* **A quantity.** A finite threshold inside the metric's own domain. A ratio
  above 1, a negative duration or a NaN names nothing a query could return.
* **A direction that matches the metric.** "Availability below 0.99" and
  "error rate above 2%" are assertions; "availability above 0.99" as a
  *ceiling* is not the claim anyone means. Each metric declares which
  comparisons express a reliability claim about it.
* **A window.** A measurement is taken over a period; without one there is
  nothing to aggregate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..db.enums import ComparisonOperator, HypothesisMetric

STATEMENT_MAX_LENGTH: Final = 500
TARGET_SERVICE_MAX_LENGTH: Final = 200

#: A window has to have a duration. The design's shortest stage is 60s, so a
#: window longer than a day is far likelier to be a unit mistake than intent.
MINIMUM_WINDOW_SECONDS: Final = 1
MAXIMUM_WINDOW_SECONDS: Final = 86_400

#: Ratios are fractions, not percentages: 0.99, never 99. Storing both
#: spellings in one column is how a 99% availability target silently becomes
#: a 9900% one.
RATIO_MINIMUM: Final = 0.0
RATIO_MAXIMUM: Final = 1.0

_AT_LEAST = frozenset({ComparisonOperator.GREATER_THAN, ComparisonOperator.GREATER_OR_EQUAL})
_AT_MOST = frozenset({ComparisonOperator.LESS_THAN, ComparisonOperator.LESS_OR_EQUAL})


class HypothesisSpecError(ValueError):
    """An assertion was rejected before it could be stored."""


@dataclass(frozen=True, slots=True)
class MetricDomain:
    """What a threshold for one metric may say, and which way it may point."""

    unit: str
    minimum: float
    maximum: float | None
    comparisons: frozenset[ComparisonOperator]
    #: Whether a verdict for this metric is drawn from a population of
    #: requests, and so subject to the design's significance floor.
    request_based: bool
    description: str


#: One row per metric. Everything the schema and the predicates need to know
#: about a metric is here, so the two cannot come to disagree about it.
METRIC_DOMAINS: Final[dict[HypothesisMetric, MetricDomain]] = {
    HypothesisMetric.AVAILABILITY: MetricDomain(
        unit="ratio",
        minimum=RATIO_MINIMUM,
        maximum=RATIO_MAXIMUM,
        # A floor: the claim is that availability stays at or above a level.
        comparisons=frozenset(_AT_LEAST),
        request_based=True,
        description="successful responses as a fraction of requests",
    ),
    HypothesisMetric.ERROR_RATE: MetricDomain(
        unit="ratio",
        minimum=RATIO_MINIMUM,
        maximum=RATIO_MAXIMUM,
        # A ceiling: the claim is that errors stay at or below a level.
        comparisons=frozenset(_AT_MOST),
        request_based=True,
        description="failed responses as a fraction of requests",
    ),
    HypothesisMetric.P95_LATENCY_MS: MetricDomain(
        unit="milliseconds",
        minimum=0.0,
        maximum=None,
        comparisons=frozenset(_AT_MOST),
        request_based=True,
        description="95th percentile response time",
    ),
    HypothesisMetric.THROUGHPUT_RPS: MetricDomain(
        unit="requests per second",
        minimum=0.0,
        maximum=None,
        comparisons=frozenset(_AT_LEAST),
        request_based=True,
        description="requests served per second",
    ),
    HypothesisMetric.RECOVERY_SECONDS: MetricDomain(
        unit="seconds",
        minimum=0.0,
        maximum=None,
        comparisons=frozenset(_AT_MOST),
        # One duration, not a population. The significance floor counts
        # requests, so applying it here would make every recovery-time
        # assertion permanently inconclusive.
        request_based=False,
        description="time from fault termination to the metric returning to baseline",
    ),
}


def metric_domain(metric: HypothesisMetric) -> MetricDomain:
    """What may be asserted about ``metric``."""
    return METRIC_DOMAINS[metric]


class HypothesisSpec(BaseModel):
    """One assertion, validated to the point where it can be compiled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: str = Field(min_length=1, max_length=STATEMENT_MAX_LENGTH)
    metric: HypothesisMetric
    comparison: ComparisonOperator
    threshold: float
    window_seconds: int = Field(
        ge=MINIMUM_WINDOW_SECONDS, le=MAXIMUM_WINDOW_SECONDS
    )
    target_service: str | None = Field(
        default=None, max_length=TARGET_SERVICE_MAX_LENGTH
    )

    @field_validator("statement", mode="after")
    @classmethod
    def _reject_blank_statement(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()

    @field_validator("target_service", mode="after")
    @classmethod
    def _reject_blank_target(cls, value: str | None) -> str | None:
        """``None`` means "the system as a whole"; `"  "` means a mistake."""
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError(
                "must name a service, or be omitted for the whole system"
            )
        return stripped

    @field_validator("threshold", mode="after")
    @classmethod
    def _require_a_finite_quantity(cls, value: float) -> float:
        """NaN and infinity are the literal case of no measurable quantity."""
        if math.isnan(value):
            raise ValueError("must be a number, not NaN")
        if math.isinf(value):
            raise ValueError("must be finite")
        return value

    @model_validator(mode="after")
    def _require_threshold_in_the_metric_domain(self) -> HypothesisSpec:
        domain = METRIC_DOMAINS[self.metric]
        if self.threshold < domain.minimum:
            raise ValueError(
                f"{self.metric.value} is measured in {domain.unit} and cannot"
                f" be below {domain.minimum}"
            )
        if domain.maximum is not None and self.threshold > domain.maximum:
            raise ValueError(
                f"{self.metric.value} is a {domain.unit} between"
                f" {domain.minimum} and {domain.maximum};"
                f" {self.threshold} looks like a percentage"
            )
        return self

    @model_validator(mode="after")
    def _require_a_direction_that_fits_the_metric(self) -> HypothesisSpec:
        domain = METRIC_DOMAINS[self.metric]
        if self.comparison not in domain.comparisons:
            allowed = ", ".join(sorted(one.value for one in domain.comparisons))
            raise ValueError(
                f"{self.metric.value} ({domain.description}) is asserted with"
                f" {allowed}, not {self.comparison.value}"
            )
        return self

    @property
    def is_request_based(self) -> bool:
        """Whether this assertion is subject to the significance floor."""
        return METRIC_DOMAINS[self.metric].request_based

    @property
    def unit(self) -> str:
        return METRIC_DOMAINS[self.metric].unit
