"""Task 10 acceptance: each assertion type compiles to an exercised predicate.

Every metric gets the same three cases -- clearly satisfied, clearly
violated, and exactly on the boundary -- because the boundary is where a
`<` written for a `<=` hides.
"""

from __future__ import annotations

import math

import pytest

from chaos_platform.db.enums import ComparisonOperator, HypothesisMetric, Verdict
from chaos_platform.hypothesis import (
    HypothesisSpec,
    Measurement,
    compile_predicate,
)
from chaos_platform.hypothesis.predicates import (
    SIGNIFICANCE_FLOOR_REQUESTS,
    MeasurementError,
    describe,
)

ABOVE_FLOOR = SIGNIFICANCE_FLOOR_REQUESTS * 5


def _spec(
    metric: HypothesisMetric,
    comparison: ComparisonOperator,
    threshold: float,
) -> HypothesisSpec:
    return HypothesisSpec(
        statement=f"{metric.value} holds",
        metric=metric,
        comparison=comparison,
        threshold=threshold,
        window_seconds=120,
        target_service="checkout",
    )


def _verdict(spec: HypothesisSpec, value: float, samples: int = ABOVE_FLOOR) -> Verdict:
    predicate = compile_predicate(spec)
    return predicate(
        Measurement(value=value, sample_count=samples, window_seconds=120)
    ).verdict


# --------------------------------------------------------------------------
# One block per assertion type named in the task.
# --------------------------------------------------------------------------


class TestServiceAvailability:
    SPEC = _spec(
        HypothesisMetric.AVAILABILITY, ComparisonOperator.GREATER_OR_EQUAL, 0.99
    )

    def test_above_the_floor_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 0.999) is Verdict.SATISFIED

    def test_below_the_floor_is_violated(self) -> None:
        assert _verdict(self.SPEC, 0.95) is Verdict.VIOLATED

    def test_exactly_at_the_threshold_is_satisfied(self) -> None:
        """`gte` includes the boundary; a `gt` here would be a silent bug."""
        assert _verdict(self.SPEC, 0.99) is Verdict.SATISFIED


class TestErrorRateCeiling:
    SPEC = _spec(HypothesisMetric.ERROR_RATE, ComparisonOperator.LESS_OR_EQUAL, 0.02)

    def test_under_the_ceiling_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 0.001) is Verdict.SATISFIED

    def test_over_the_ceiling_is_violated(self) -> None:
        assert _verdict(self.SPEC, 0.2) is Verdict.VIOLATED

    def test_exactly_at_the_ceiling_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 0.02) is Verdict.SATISFIED


class TestLatencyPercentileThreshold:
    SPEC = _spec(HypothesisMetric.P95_LATENCY_MS, ComparisonOperator.LESS_THAN, 500.0)

    def test_under_the_threshold_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 120.0) is Verdict.SATISFIED

    def test_over_the_threshold_is_violated(self) -> None:
        assert _verdict(self.SPEC, 900.0) is Verdict.VIOLATED

    def test_exactly_at_the_threshold_is_violated(self) -> None:
        """`lt` excludes the boundary, and that distinction must survive."""
        assert _verdict(self.SPEC, 500.0) is Verdict.VIOLATED


class TestThroughput:
    SPEC = _spec(HypothesisMetric.THROUGHPUT_RPS, ComparisonOperator.GREATER_THAN, 50.0)

    def test_above_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 120.0) is Verdict.SATISFIED

    def test_below_is_violated(self) -> None:
        assert _verdict(self.SPEC, 10.0) is Verdict.VIOLATED

    def test_exactly_at_the_threshold_is_violated(self) -> None:
        assert _verdict(self.SPEC, 50.0) is Verdict.VIOLATED


class TestRecoveryTimeBound:
    SPEC = _spec(
        HypothesisMetric.RECOVERY_SECONDS, ComparisonOperator.LESS_OR_EQUAL, 180.0
    )

    def test_within_the_bound_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 42.0) is Verdict.SATISFIED

    def test_beyond_the_bound_is_violated(self) -> None:
        assert _verdict(self.SPEC, 600.0) is Verdict.VIOLATED

    def test_exactly_at_the_bound_is_satisfied(self) -> None:
        assert _verdict(self.SPEC, 180.0) is Verdict.SATISFIED


def test_every_metric_has_a_predicate_test_block() -> None:
    """Guards the acceptance criterion itself against a new metric."""
    covered = {
        block.SPEC.metric
        for block in (
            TestServiceAvailability,
            TestErrorRateCeiling,
            TestLatencyPercentileThreshold,
            TestThroughput,
            TestRecoveryTimeBound,
        )
    }

    assert covered == set(HypothesisMetric)


# --------------------------------------------------------------------------
# The significance floor (design section 8, F11).
# --------------------------------------------------------------------------


@pytest.mark.parametrize("samples", [0, 1, SIGNIFICANCE_FLOOR_REQUESTS - 1])
def test_a_request_based_assertion_below_the_floor_is_inconclusive(
    samples: int,
) -> None:
    """"never satisfied" -- and not violated either: it is not evidence."""
    spec = _spec(
        HypothesisMetric.AVAILABILITY, ComparisonOperator.GREATER_OR_EQUAL, 0.99
    )

    assert _verdict(spec, 1.0, samples) is Verdict.INCONCLUSIVE
    assert _verdict(spec, 0.0, samples) is Verdict.INCONCLUSIVE


def test_exactly_at_the_floor_is_decided() -> None:
    """"at least 100 requests" includes 100."""
    spec = _spec(
        HypothesisMetric.AVAILABILITY, ComparisonOperator.GREATER_OR_EQUAL, 0.99
    )

    assert _verdict(spec, 1.0, SIGNIFICANCE_FLOOR_REQUESTS) is Verdict.SATISFIED


def test_a_recovery_bound_is_decided_without_a_request_population() -> None:
    """A duration is one observation; the floor counts requests.

    Applying it here would make every recovery-time assertion permanently
    inconclusive, which cannot be what section 8 intends.
    """
    spec = _spec(
        HypothesisMetric.RECOVERY_SECONDS, ComparisonOperator.LESS_OR_EQUAL, 180.0
    )

    assert _verdict(spec, 42.0, samples=0) is Verdict.SATISFIED
    assert _verdict(spec, 600.0, samples=0) is Verdict.VIOLATED


# --------------------------------------------------------------------------
# The evaluation carries its reasoning.
# --------------------------------------------------------------------------


def test_an_evaluation_explains_itself() -> None:
    spec = _spec(HypothesisMetric.ERROR_RATE, ComparisonOperator.LESS_OR_EQUAL, 0.02)
    evaluation = compile_predicate(spec)(
        Measurement(value=0.5, sample_count=ABOVE_FLOOR, window_seconds=120)
    )

    assert evaluation.verdict is Verdict.VIOLATED
    assert not evaluation.holds
    assert "0.5" in evaluation.reason
    assert "checkout" in evaluation.reason


def test_an_inconclusive_evaluation_names_the_floor() -> None:
    spec = _spec(
        HypothesisMetric.AVAILABILITY, ComparisonOperator.GREATER_OR_EQUAL, 0.99
    )
    evaluation = compile_predicate(spec)(
        Measurement(value=1.0, sample_count=3, window_seconds=120)
    )

    assert str(SIGNIFICANCE_FLOOR_REQUESTS) in evaluation.reason
    assert "3 requests" in evaluation.reason


def test_the_description_reads_as_the_assertion() -> None:
    spec = _spec(HypothesisMetric.P95_LATENCY_MS, ComparisonOperator.LESS_THAN, 500.0)

    assert describe(spec) == (
        "checkout: p95_latency_ms below 500.0 milliseconds over 120s"
    )


def test_an_assertion_about_the_whole_system_says_so() -> None:
    spec = HypothesisSpec(
        statement="the system stays up",
        metric=HypothesisMetric.AVAILABILITY,
        comparison=ComparisonOperator.GREATER_OR_EQUAL,
        threshold=0.99,
        window_seconds=120,
    )

    assert describe(spec).startswith("the system:")


# --------------------------------------------------------------------------
# A measurement that is not a quantity.
# --------------------------------------------------------------------------


def test_a_nan_measurement_is_refused_rather_than_compared() -> None:
    """Every comparison with NaN is False, so it would read as VIOLATED."""
    with pytest.raises(MeasurementError):
        Measurement(value=math.nan, sample_count=ABOVE_FLOOR, window_seconds=120)


def test_a_negative_sample_count_is_refused() -> None:
    with pytest.raises(MeasurementError):
        Measurement(value=1.0, sample_count=-1, window_seconds=120)


@pytest.mark.parametrize("window", [0, -120])
def test_a_measurement_with_no_window_is_refused(window: int) -> None:
    with pytest.raises(MeasurementError):
        Measurement(value=1.0, sample_count=ABOVE_FLOOR, window_seconds=window)


def test_a_predicate_is_reusable_across_measurements() -> None:
    """Compiled once per hypothesis, called once per stage."""
    spec = _spec(HypothesisMetric.ERROR_RATE, ComparisonOperator.LESS_OR_EQUAL, 0.02)
    predicate = compile_predicate(spec)
    readings = [0.0, 0.5, 0.01]

    verdicts = [
        predicate(
            Measurement(value=value, sample_count=ABOVE_FLOOR, window_seconds=120)
        ).verdict
        for value in readings
    ]

    assert verdicts == [Verdict.SATISFIED, Verdict.VIOLATED, Verdict.SATISFIED]
