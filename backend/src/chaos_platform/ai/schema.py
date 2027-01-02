"""The only shapes the model is allowed to answer in.

Design section 11: structured output only. These models are both halves of
that -- their JSON schema is what the request asks the model to fill in, and
the same models are what the boundary parses the answer back into. One
declaration, so the request and the check cannot drift apart.

Two deliberate omissions:

* **No field carries an action this module decides on.** ``action`` and
  ``severity`` are a plain string and a plain integer here. Whether a value is
  permitted is :mod:`chaos_platform.faults`'s answer, not this module's. A
  ``Literal`` of fault kinds or a ``ge=1, le=5`` on severity would be a second
  allowlist, and the moment the catalog changed it would be a *wrong* second
  allowlist.
* **No free-form container.** Parameter values are scalars, never nested
  objects or lists, so there is nowhere to hide a structure the text scan
  walks past.
"""

from __future__ import annotations

from typing import Any, Final, Mapping

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
)

from ..db.enums import AiPurpose

TITLE_MAX_LENGTH: Final = 200
NARRATIVE_MAX_LENGTH: Final = 2_000
SERVICE_NAME_MAX_LENGTH: Final = 200
EVIDENCE_MAX_LENGTH: Final = 300
STATEMENT_MAX_LENGTH: Final = 500

#: An experiment nobody can reason about is not a proposal. The caps are
#: generous enough for a real suggestion and small enough that a runaway
#: generation is refused rather than stored.
MAX_FAULTS_PER_PROPOSAL: Final = 5
MAX_FINDINGS_PER_ANALYSIS: Final = 20

#: A parameter value is one JSON scalar. ``bool`` is absent on purpose: it is
#: an ``int`` in Python, so admitting it would let ``true`` arrive where the
#: catalog documents a number and be read as 1.
ParameterValue = StrictInt | StrictFloat | StrictStr


class StructuredOutput(BaseModel):
    """Base of every response shape: closed, frozen and never blank."""

    model_config = ConfigDict(
        # An ignored extra field is a channel the boundary cannot see.
        extra="forbid",
        frozen=True,
    )

    @field_validator("*", mode="after")
    @classmethod
    def _reject_blank_text(cls, value: Any) -> Any:
        """Refuse whitespace-only text without rewriting it.

        Stripping would be a repair, and this boundary does not repair: the
        value is returned exactly as it arrived, or it is refused.
        """
        if isinstance(value, str) and not value.strip():
            raise ValueError("must not be blank")
        return value


class ProposedFault(StructuredOutput):
    """One fault the model suggests. Every field is checked by the registry."""

    action: StrictStr = Field(max_length=TITLE_MAX_LENGTH)
    severity: StrictInt
    parameters: dict[StrictStr, ParameterValue] = Field(default_factory=dict)


class ExperimentProposal(StructuredOutput):
    """A suggested experiment. It is a suggestion: nothing here executes."""

    title: StrictStr = Field(min_length=1, max_length=TITLE_MAX_LENGTH)
    rationale: StrictStr = Field(min_length=1, max_length=NARRATIVE_MAX_LENGTH)
    target_service: StrictStr = Field(
        min_length=1, max_length=SERVICE_NAME_MAX_LENGTH
    )
    faults: tuple[ProposedFault, ...] = Field(
        min_length=1, max_length=MAX_FAULTS_PER_PROPOSAL
    )


class AnalysisFinding(StructuredOutput):
    """One claim about a run, and the evidence reference behind it."""

    statement: StrictStr = Field(min_length=1, max_length=STATEMENT_MAX_LENGTH)
    evidence: StrictStr = Field(min_length=1, max_length=EVIDENCE_MAX_LENGTH)


class RunAnalysis(StructuredOutput):
    """Evidence-grounded narrative about a finished run."""

    summary: StrictStr = Field(min_length=1, max_length=NARRATIVE_MAX_LENGTH)
    findings: tuple[AnalysisFinding, ...] = Field(
        default=(), max_length=MAX_FINDINGS_PER_ANALYSIS
    )


#: Why the model was called, to the shape its answer must take.
SCHEMA_FOR_PURPOSE: Final[Mapping[AiPurpose, type[StructuredOutput]]] = {
    AiPurpose.EXPERIMENT_PROPOSAL: ExperimentProposal,
    AiPurpose.RUN_ANALYSIS: RunAnalysis,
}


def schema_for(purpose: AiPurpose) -> type[StructuredOutput]:
    """The model class ``purpose`` must answer in."""
    return SCHEMA_FOR_PURPOSE[purpose]


def json_schema_for(purpose: AiPurpose) -> dict[str, Any]:
    """The JSON schema sent with the request, constraining the answer."""
    return schema_for(purpose).model_json_schema()
