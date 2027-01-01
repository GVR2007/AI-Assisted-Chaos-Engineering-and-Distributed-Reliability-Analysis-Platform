"""One valid row of every model, wired into a single consistent graph.

Shared by the round-trip test and the invariant tests, so a schema change
breaks one builder rather than five test files.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from chaos_platform.db.enums import (
    AiOutcome,
    AiPurpose,
    ComparisonOperator,
    ExperimentStatus,
    FaultKind,
    HypothesisMetric,
    InjectionState,
    LeaseState,
    RunStatus,
    SafetyEventKind,
    SafetyEventSeverity,
    SafetyEventSource,
    StageKind,
    StageStatus,
    TelemetryBackend,
    TelemetryKind,
    Verdict,
)
from chaos_platform.db.models import (
    AiAuditRecord,
    Experiment,
    Fault,
    Hypothesis,
    InjectionLedgerEntry,
    PolicySnapshot,
    Run,
    SafetyEvent,
    Stage,
    TargetLease,
    TelemetryReference,
)
from chaos_platform.safety import append_safety_event

ACTOR = "operator@chaos.local"
DEFAULT_TARGET = "demo-orders"
FAULT_DURATION_SECONDS = 120
WINDOW_START = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MODEL_ID = "claude-pinned-model-id"

# The pre-injection state a restore reads back, and the inverse of the
# forward operation that produced it (design section 10).
PRE_INJECTION_STATE = {
    "cpu_quota_micros": 100_000,
    "restart_policy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
    "toxiproxy": {"enabled": True, "toxics": []},
}
FORWARD_OPERATION = {"operation": "update_cpu_quota", "cpu_quota_micros": 25_000}
INVERSE_OPERATION = {"operation": "update_cpu_quota", "cpu_quota_micros": 100_000}


@dataclass(frozen=True)
class SampleGraph:
    """One persisted row of every model."""

    policy: PolicySnapshot
    experiment: Experiment
    hypothesis: Hypothesis
    fault: Fault
    run: Run
    stage: Stage
    injection: InjectionLedgerEntry
    safety_event: SafetyEvent
    telemetry: TelemetryReference
    lease: TargetLease
    ai_record: AiAuditRecord

    def as_mapping(self) -> dict[str, object]:
        """Return every row keyed by its attribute name."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _policy(suffix: str) -> PolicySnapshot:
    return PolicySnapshot.of(
        name="default", document={"max_severity": 3, "suffix": suffix}
    )


def _experiment(suffix: str) -> Experiment:
    return Experiment(
        name=f"cpu-contention-on-orders-{suffix}",
        description="Starve orders of CPU and watch the gateway.",
        environment="demo",
        status=ExperimentStatus.READY,
        created_by=ACTOR,
    )


def _hypothesis(experiment: Experiment) -> Hypothesis:
    return Hypothesis(
        experiment=experiment,
        statement="The gateway keeps its error rate under 5% while orders is starved.",
        metric=HypothesisMetric.ERROR_RATE,
        comparison=ComparisonOperator.LESS_OR_EQUAL,
        threshold=0.05,
        target_service="demo-gateway",
        window_seconds=120,
    )


def _fault(experiment: Experiment, target: str) -> Fault:
    return Fault(
        experiment=experiment,
        kind=FaultKind.CPU_CONTENTION,
        target=target,
        severity=3,
        duration_seconds=FAULT_DURATION_SECONDS,
        parameters={"quota_remaining_percent": 25},
    )


def _run(experiment: Experiment, policy: PolicySnapshot) -> Run:
    return Run(
        experiment=experiment,
        policy_snapshot=policy,
        status=RunStatus.RUNNING,
        verdict=Verdict.INCONCLUSIVE,
        requested_by=ACTOR,
        started_at=WINDOW_START,
        load_profile="steady",
        generator_version="traffic-driver-0.1.0",
        image_digests={"demo-orders": "sha256:" + "a" * 64},
        ai_model_id=MODEL_ID,
    )


def _stage(run: Run, *, kind: StageKind, sequence: int, status: StageStatus) -> Stage:
    return Stage(
        run=run,
        kind=kind,
        sequence=sequence,
        status=status,
        planned_duration_seconds=FAULT_DURATION_SECONDS,
        started_at=WINDOW_START if status is StageStatus.RUNNING else None,
    )


def _injection(
    run: Run, fault: Fault, stage: Stage, *, target: str, state: InjectionState
) -> InjectionLedgerEntry:
    return InjectionLedgerEntry(
        run=run,
        fault=fault,
        stage=stage,
        adapter="docker",
        target=target,
        state=state,
        forward_operation=FORWARD_OPERATION,
        inverse_operation=INVERSE_OPERATION,
        pre_injection_state=PRE_INJECTION_STATE,
        actor=ACTOR,
        injected_at=WINDOW_START if state is InjectionState.INJECTED else None,
    )


def _telemetry(run: Run, stage: Stage) -> TelemetryReference:
    return TelemetryReference(
        run=run,
        stage=stage,
        kind=TelemetryKind.METRIC_SERIES,
        backend=TelemetryBackend.PROMETHEUS,
        service="demo-gateway",
        query=(
            "histogram_quantile(0.95, "
            "rate(http_request_duration_seconds_bucket[1m]))"
        ),
        window_start=WINDOW_START,
        window_end=WINDOW_START + timedelta(seconds=FAULT_DURATION_SECONDS),
        sample={"values": [[1767268800, "0.41"], [1767268805, "0.55"]]},
        retention_expires_at=WINDOW_START + timedelta(days=30),
    )


def _lease(run: Run, experiment: Experiment, target: str) -> TargetLease:
    return TargetLease(
        target=target,
        run=run,
        experiment=experiment,
        state=LeaseState.ACTIVE,
        holder=ACTOR,
        acquired_at=WINDOW_START,
        expires_at=WINDOW_START + timedelta(seconds=FAULT_DURATION_SECONDS),
    )


def _ai_record(run: Run) -> AiAuditRecord:
    return AiAuditRecord(
        run=run,
        purpose=AiPurpose.RUN_ANALYSIS,
        outcome=AiOutcome.ACCEPTED,
        model_id=MODEL_ID,
        prompt="Summarise the evidence for this run.",
        response={"summary": "Gateway error rate rose with the fault window."},
        latency_ms=1200,
        input_tokens=820,
        output_tokens=140,
    )


def build_additional_run(session: Session, graph: SampleGraph) -> Run:
    """Persist a second run of the same experiment, with no safety events.

    Safety events outlive their run by design, so a run that has any cannot
    be deleted; a cascade test needs a run that has none.
    """
    run = _run(graph.experiment, graph.policy)
    stage = _stage(
        run, kind=StageKind.BASELINE, sequence=1, status=StageStatus.PENDING
    )
    injection = _injection(
        run,
        graph.fault,
        stage,
        target=graph.fault.target,
        state=InjectionState.PENDING,
    )
    session.add_all([run, stage, injection])
    session.flush()
    return run


def build_graph(session: Session, *, target: str = DEFAULT_TARGET) -> SampleGraph:
    """Persist one row of every model and return them.

    The rows are flushed, not committed: the caller's transaction decides
    whether they survive.
    """
    suffix = uuid.uuid4().hex[:8]
    policy = _policy(suffix)
    experiment = _experiment(suffix)
    fault = _fault(experiment, target)
    run = _run(experiment, policy)
    stage = _stage(run, kind=StageKind.FAULT, sequence=2, status=StageStatus.RUNNING)
    rows = {
        "policy": policy,
        "experiment": experiment,
        "hypothesis": _hypothesis(experiment),
        "fault": fault,
        "run": run,
        "stage": stage,
        "injection": _injection(
            run, fault, stage, target=target, state=InjectionState.INJECTED
        ),
        "telemetry": _telemetry(run, stage),
        "lease": _lease(run, experiment, target),
        "ai_record": _ai_record(run),
    }
    session.add_all(rows.values())
    session.flush()

    lease_id = rows["lease"].id
    rows["safety_event"] = append_safety_event(
        session,
        kind=SafetyEventKind.LEASE_ACQUIRED,
        severity=SafetyEventSeverity.INFO,
        source=SafetyEventSource.ORCHESTRATOR,
        actor=ACTOR,
        summary=f"Lease acquired on {target}",
        run_id=run.id,
        target=target,
        detail={"lease_id": str(lease_id)},
    )
    return SampleGraph(**rows)
