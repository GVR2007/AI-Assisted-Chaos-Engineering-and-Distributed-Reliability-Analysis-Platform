"""The shape of an experiment, validated before anything is stored or run.

An experiment names what to break, how hard, for how long, over what scope,
and what it claims will remain true. Every one of those is refused
specifically when it is wrong, because "invalid experiment" tells an operator
nothing about which part to correct.

Nothing here declares a rule that already exists elsewhere:

* the severity a fault may take comes from the **fault allowlist**
  (:mod:`chaos_platform.faults`), per adapter, not from a local 1-5 range;
* the targets come from :mod:`chaos_platform.targets`;
* the hypotheses are :class:`~chaos_platform.hypothesis.HypothesisSpec`.

That is deliberate. Two modules each keeping their own copy of the severity
scale is exactly how the control plane came to accept five fault
combinations the allowlist refuses -- issue #18.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..db.enums import FaultKind
from ..db.models.experiment import MIN_STAGE_SECONDS
from ..faults import (
    MAXIMUM_SEVERITY,
    MINIMUM_SEVERITY,
    FaultNotPermittedError,
    action_for,
    severity_parameters,
)
from ..hypothesis import HypothesisSpec
from ..targets import (
    TargetError,
    require_demo_container,
    require_demo_service,
)

NAME_MAX_LENGTH: Final = 200
DESCRIPTION_MAX_LENGTH: Final = 2000

#: Design section 8: "No stage may be shorter than 60s", and the fault stage's
#: minimum is 120s. A fault shorter than the stage that contains it cannot be
#: measured against a 30s settle delay plus a scrape interval.
#:
#: Imported, not redeclared. The database already enforces this as a CHECK
#: built from MIN_STAGE_SECONDS, and a second copy here is the shape of
#: issue #18 in a new field: two modules owning one number, each citing the
#: same design section, until one is raised and the spec starts accepting
#: durations the database refuses.
MINIMUM_DURATION_SECONDS: Final = MIN_STAGE_SECONDS
#: An upper bound so a unit mistake -- milliseconds passed as seconds -- is
#: refused rather than scheduling a fault for eleven days.
MAXIMUM_DURATION_SECONDS: Final = 3600


class ExperimentScope(StrEnum):
    """What a fault applies to."""

    CONTAINER = "container"
    """One named container. The target is a container name."""

    SERVICE = "service"
    """Every container of one service. The target is a compose service name."""


class ExperimentSpecError(ValueError):
    """An experiment was rejected before it could be stored."""


class ExperimentSpec(BaseModel):
    """One experiment, validated to the point where it could be scheduled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)

    #: What to break. Validated against the allowlist that matches the scope.
    target: str = Field(min_length=1)
    scope: ExperimentScope = ExperimentScope.CONTAINER

    fault_kind: FaultKind
    severity: int = Field(ge=MINIMUM_SEVERITY, le=MAXIMUM_SEVERITY)
    duration_seconds: int = Field(
        ge=MINIMUM_DURATION_SECONDS, le=MAXIMUM_DURATION_SECONDS
    )

    #: What the experiment claims stays true. At least one: an experiment with
    #: no hypothesis produces a run nothing can decide.
    hypotheses: tuple[HypothesisSpec, ...] = Field(min_length=1)

    @field_validator("name", "description", mode="after")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("name", mode="after")
    @classmethod
    def _reject_blank_name(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _require_a_target_on_the_allowlist(self) -> ExperimentSpec:
        """Refuse an unknown target, and a platform container by its own name.

        The scope decides which allowlist applies: a container-scoped
        experiment names a container, a service-scoped one names a service.
        Checking a container name against the service list would reject a
        correct experiment, and accepting either against both would let a
        service-scoped fault name one container and silently hit them all.
        """
        check = (
            require_demo_container
            if self.scope is ExperimentScope.CONTAINER
            else require_demo_service
        )
        try:
            canonical = check(self.target)
        except TargetError as refusal:
            raise ValueError(str(refusal)) from None
        # Keep what was validated, not what was typed. `_require` strips and
        # returns the cleaned name, and throwing that away meant a padded
        # target was accepted and then frozen with its padding: no Docker or
        # compose lookup matches "  chaos-demo-orders  ", and a later
        # per-target lease keyed on the raw string would treat it as a
        # different container from the one on the allowlist. It also made a
        # correct spec fail, because HypothesisSpec strips target_service
        # and this did not, so the two no longer compared equal.
        if canonical != self.target:
            object.__setattr__(self, "target", canonical)
        return self

    @model_validator(mode="after")
    def _require_a_severity_the_allowlist_defines(self) -> ExperimentSpec:
        """Ask the fault catalog, which supports different levels per adapter.

        Service termination exists only at 3 and 5; temporary unavailability
        only at 1 to 3. A 1-5 check alone would store an experiment that can
        never be injected.
        """
        try:
            severity_parameters(self.fault_kind, self.severity)
        except FaultNotPermittedError as refusal:
            raise ValueError(str(refusal)) from None
        return self

    @model_validator(mode="after")
    def _require_hypotheses_about_this_experiment(self) -> ExperimentSpec:
        """Every hypothesis must name this experiment's target, or nothing.

        A hypothesis about an unrelated service would be evaluated against
        telemetry the fault never touched, and satisfied for the wrong reason.
        """
        for hypothesis in self.hypotheses:
            named = hypothesis.target_service
            if named is not None and named != self.target:
                raise ValueError(
                    f"hypothesis {named!r} does not name this experiment's"
                    f" target {self.target!r}; omit the target to assert about"
                    " the system as a whole"
                )
        return self

    @property
    def fault_parameters(self) -> dict[str, object]:
        """The parameters this experiment's severity resolves to."""
        return severity_parameters(self.fault_kind, self.severity)

    @property
    def supported_severities(self) -> tuple[int, ...]:
        """The levels this experiment's adapter defines."""
        return action_for(self.fault_kind).supported_severities
