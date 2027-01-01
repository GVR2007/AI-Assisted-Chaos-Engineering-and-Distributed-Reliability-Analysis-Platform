"""Experiment definitions: the validated shape a run is built from."""

from .spec import (
    MAXIMUM_DURATION_SECONDS,
    MINIMUM_DURATION_SECONDS,
    ExperimentScope,
    ExperimentSpec,
    ExperimentSpecError,
)

__all__ = [
    "MAXIMUM_DURATION_SECONDS",
    "MINIMUM_DURATION_SECONDS",
    "ExperimentScope",
    "ExperimentSpec",
    "ExperimentSpecError",
]
