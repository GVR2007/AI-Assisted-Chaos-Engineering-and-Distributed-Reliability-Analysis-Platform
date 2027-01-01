"""Task 10 acceptance: the schema rejects an assertion with no measurable quantity.

"Measurable" is three separate things, and each has its own refusal: a finite
threshold inside the metric's domain, a direction that expresses a claim
about that metric, and a window to aggregate over. A single "invalid" would
leave an operator guessing which one they got wrong.
"""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from chaos_platform.db.enums import ComparisonOperator, HypothesisMetric
from chaos_platform.hypothesis import HypothesisSpec, metric_domain
from chaos_platform.hypothesis.schema import (
    MAXIMUM_WINDOW_SECONDS,
    METRIC_DOMAINS,
    STATEMENT_MAX_LENGTH,
)

VALID = {
    "statement": "checkout stays available under a single-node fault",
    "metric": HypothesisMetric.AVAILABILITY,
    "comparison": ComparisonOperator.GREATER_OR_EQUAL,
    "threshold": 0.99,
    "window_seconds": 120,
}


def _spec(**overrides: object) -> HypothesisSpec:
    return HypothesisSpec(**{**VALID, **overrides})


def test_a_well_formed_assertion_is_accepted() -> None:
    spec = _spec()

    assert spec.metric is HypothesisMetric.AVAILABILITY
    assert spec.threshold == 0.99


def test_every_metric_in_the_enum_has_a_domain() -> None:
    """A metric the schema cannot describe could never be validated."""
    assert set(METRIC_DOMAINS) == set(HypothesisMetric)


# --------------------------------------------------------------------------
# No measurable quantity.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("threshold", [math.nan, math.inf, -math.inf])
def test_a_threshold_that_is_not_a_number_is_refused(threshold: float) -> None:
    """The literal case: NaN and infinity name nothing a query can return."""
    with pytest.raises(ValidationError) as caught:
        _spec(threshold=threshold)

    assert "threshold" in str(caught.value)


def test_a_missing_threshold_is_refused() -> None:
    payload = dict(VALID)
    del payload["threshold"]

    with pytest.raises(ValidationError):
        HypothesisSpec(**payload)


def test_a_missing_metric_is_refused() -> None:
    payload = dict(VALID)
    del payload["metric"]

    with pytest.raises(ValidationError):
        HypothesisSpec(**payload)


def test_an_unknown_metric_is_refused() -> None:
    with pytest.raises(ValidationError):
        _spec(metric="vibes")


def test_an_extra_field_is_refused_rather_than_silently_dropped() -> None:
    """A typo'd field name would otherwise take its value with it."""
    with pytest.raises(ValidationError):
        HypothesisSpec(**VALID, threshhold=0.5)


# --------------------------------------------------------------------------
# A quantity outside the metric's domain.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "metric", [HypothesisMetric.AVAILABILITY, HypothesisMetric.ERROR_RATE]
)
def test_a_ratio_given_as_a_percentage_is_refused(
    metric: HypothesisMetric,
) -> None:
    """99 means 9900%. Accepting both spellings in one column is the bug."""
    comparison = next(iter(metric_domain(metric).comparisons))

    with pytest.raises(ValidationError) as caught:
        _spec(metric=metric, comparison=comparison, threshold=99.0)

    assert "percentage" in str(caught.value)


@pytest.mark.parametrize(
    ("metric", "comparison"),
    [
        (HypothesisMetric.P95_LATENCY_MS, ComparisonOperator.LESS_THAN),
        (HypothesisMetric.RECOVERY_SECONDS, ComparisonOperator.LESS_THAN),
        (HypothesisMetric.THROUGHPUT_RPS, ComparisonOperator.GREATER_THAN),
    ],
)
def test_a_negative_quantity_is_refused(
    metric: HypothesisMetric, comparison: ComparisonOperator
) -> None:
    with pytest.raises(ValidationError):
        _spec(metric=metric, comparison=comparison, threshold=-1.0)


def test_a_ratio_of_exactly_one_is_accepted() -> None:
    """The boundary is inclusive: 100% availability is a legitimate claim."""
    spec = _spec(threshold=1.0)

    assert spec.threshold == 1.0


# --------------------------------------------------------------------------
# A direction that does not express a claim about the metric.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metric", "comparison"),
    [
        (HypothesisMetric.AVAILABILITY, ComparisonOperator.LESS_THAN),
        (HypothesisMetric.AVAILABILITY, ComparisonOperator.LESS_OR_EQUAL),
        (HypothesisMetric.ERROR_RATE, ComparisonOperator.GREATER_THAN),
        (HypothesisMetric.P95_LATENCY_MS, ComparisonOperator.GREATER_OR_EQUAL),
        (HypothesisMetric.THROUGHPUT_RPS, ComparisonOperator.LESS_THAN),
        (HypothesisMetric.RECOVERY_SECONDS, ComparisonOperator.GREATER_THAN),
    ],
)
def test_a_direction_that_contradicts_the_metric_is_refused(
    metric: HypothesisMetric, comparison: ComparisonOperator
) -> None:
    """"Availability at most 0.99" is not the claim anyone means."""
    with pytest.raises(ValidationError) as caught:
        _spec(metric=metric, comparison=comparison, threshold=0.5)

    assert metric.value in str(caught.value)


@pytest.mark.parametrize("metric", list(HypothesisMetric))
def test_every_metric_accepts_the_directions_its_domain_declares(
    metric: HypothesisMetric,
) -> None:
    """The control: the rule must let the right assertions through."""
    domain = metric_domain(metric)
    threshold = 0.5 if domain.maximum is not None else 250.0

    for comparison in domain.comparisons:
        spec = _spec(metric=metric, comparison=comparison, threshold=threshold)
        assert spec.comparison is comparison


# --------------------------------------------------------------------------
# No window.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("window", [0, -1, -120])
def test_a_window_that_is_not_a_period_is_refused(window: int) -> None:
    with pytest.raises(ValidationError):
        _spec(window_seconds=window)


def test_an_implausibly_long_window_is_refused() -> None:
    """Far likelier a unit mistake -- milliseconds for seconds -- than intent."""
    with pytest.raises(ValidationError):
        _spec(window_seconds=MAXIMUM_WINDOW_SECONDS + 1)


# --------------------------------------------------------------------------
# The statement and the target.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("statement", ["", "   ", "\t\n"])
def test_a_blank_statement_is_refused(statement: str) -> None:
    with pytest.raises(ValidationError):
        _spec(statement=statement)


def test_an_oversized_statement_is_refused() -> None:
    with pytest.raises(ValidationError):
        _spec(statement="x" * (STATEMENT_MAX_LENGTH + 1))


def test_a_statement_is_stored_stripped() -> None:
    assert _spec(statement="  holds  ").statement == "holds"


def test_an_omitted_target_means_the_whole_system() -> None:
    assert _spec().target_service is None


def test_a_blank_target_is_refused_rather_than_read_as_the_whole_system() -> None:
    """Omitting it is a choice; `"   "` is a mistake that would look like one."""
    with pytest.raises(ValidationError):
        _spec(target_service="   ")


def test_a_named_target_is_stored_stripped() -> None:
    assert _spec(target_service=" checkout ").target_service == "checkout"


def test_an_accepted_assertion_is_immutable() -> None:
    """A stored hypothesis must not change under the run evaluating it."""
    spec = _spec()

    with pytest.raises(ValidationError):
        spec.threshold = 0.5  # type: ignore[misc]


def test_an_explicit_none_target_is_accepted() -> None:
    """Passing None is as valid as omitting it; the validator must allow it."""
    assert _spec(target_service=None).target_service is None


@pytest.mark.parametrize("metric", list(HypothesisMetric))
def test_each_metric_reports_whether_the_significance_floor_applies(
    metric: HypothesisMetric,
) -> None:
    """The spec exposes what the predicate will do, so a caller can explain it."""
    # Arrange
    domain = metric_domain(metric)
    spec = _spec(
        metric=metric,
        comparison=next(iter(domain.comparisons)),
        threshold=0.5 if domain.maximum is not None else 250.0,
    )

    # Assert
    assert spec.is_request_based is domain.request_based
    assert spec.unit == domain.unit


def test_only_the_recovery_bound_is_exempt_from_the_floor() -> None:
    """Pins the one judgement call in this task, so a change is deliberate."""
    exempt = {
        metric for metric, domain in METRIC_DOMAINS.items() if not domain.request_based
    }

    assert exempt == {HypothesisMetric.RECOVERY_SECONDS}
