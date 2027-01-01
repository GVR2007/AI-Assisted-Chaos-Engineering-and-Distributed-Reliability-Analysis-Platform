"""Closed vocabularies shared by the schema.

Every value is the string stored in the database, so a row stays readable in
``psql`` without a lookup table.
"""

from __future__ import annotations

from enum import Enum


class ExperimentStatus(str, Enum):
    """Lifecycle of an experiment definition."""

    DRAFT = "draft"
    READY = "ready"
    ARCHIVED = "archived"


class RunStatus(str, Enum):
    """Lifecycle of a single execution of an experiment."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    ABORTED = "aborted"
    FAILED = "failed"


class StageKind(str, Enum):
    """The orchestrator's stages, in execution order."""

    PREPARATION = "preparation"
    BASELINE = "baseline"
    FAULT = "fault"
    TERMINATION = "termination"
    RECOVERY = "recovery"


class StageStatus(str, Enum):
    """Lifecycle of one stage of a run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class FaultKind(str, Enum):
    """The permitted fault operations (design section 8)."""

    SERVICE_TERMINATION = "service_termination"
    TEMPORARY_UNAVAILABILITY = "temporary_unavailability"
    NETWORK_LATENCY = "network_latency"
    CONNECTION_INTERRUPTION = "connection_interruption"
    CPU_CONTENTION = "cpu_contention"
    MEMORY_CONTENTION = "memory_contention"


class InjectionState(str, Enum):
    """Ledger state of one fault injection.

    ``ORPHANED`` marks an injection the platform believes is still in place
    after a crash; reconciliation reads it together with the inverse
    operation recorded on the same row.
    """

    PENDING = "pending"
    INJECTED = "injected"
    RESTORED = "restored"
    RESTORE_FAILED = "restore_failed"
    ORPHANED = "orphaned"


class HypothesisMetric(str, Enum):
    """Measurable reliability assertions a hypothesis can make."""

    AVAILABILITY = "availability"
    ERROR_RATE = "error_rate"
    P95_LATENCY_MS = "p95_latency_ms"
    THROUGHPUT_RPS = "throughput_rps"
    RECOVERY_SECONDS = "recovery_seconds"


class ComparisonOperator(str, Enum):
    """How a measurement is compared with a hypothesis threshold."""

    LESS_THAN = "lt"
    LESS_OR_EQUAL = "lte"
    GREATER_THAN = "gt"
    GREATER_OR_EQUAL = "gte"


class Verdict(str, Enum):
    """Outcome of evaluating a hypothesis or a whole run.

    ``INCONCLUSIVE`` exists because design section 8 forbids ``SATISFIED``
    below the 100-request significance floor.
    """

    SATISFIED = "satisfied"
    VIOLATED = "violated"
    INCONCLUSIVE = "inconclusive"


class SafetyEventKind(str, Enum):
    """What a safety-event entry records."""

    POLICY_REFUSAL = "policy_refusal"
    LEASE_REFUSAL = "lease_refusal"
    LEASE_ACQUIRED = "lease_acquired"
    LEASE_RELEASED = "lease_released"
    GUARD_BREACH = "guard_breach"
    AUTOMATIC_ABORT = "automatic_abort"
    EMERGENCY_STOP = "emergency_stop"
    RESTORE_FAILURE = "restore_failure"
    CONTROL_ACTION = "control_action"


class SafetyEventSeverity(str, Enum):
    """How loudly a safety event should read."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class SafetyEventSource(str, Enum):
    """The single writer that appended a safety event.

    Design section 9 gives the safety-event model one owner and exactly two
    writers: the run orchestrator and the control plane.
    """

    ORCHESTRATOR = "orchestrator"
    CONTROL_PLANE = "control_plane"


class TelemetryKind(str, Enum):
    """The class of evidence a telemetry reference materialises."""

    METRIC_SERIES = "metric_series"
    TRACE = "trace"
    LOG = "log"


class TelemetryBackend(str, Enum):
    """Where the evidence was read from (design section 6)."""

    PROMETHEUS = "prometheus"
    TEMPO = "tempo"
    LOKI = "loki"


class LeaseState(str, Enum):
    """Lifecycle of a per-target lease."""

    ACTIVE = "active"
    RELEASED = "released"
    EXPIRED = "expired"


class AiPurpose(str, Enum):
    """Why the model was called. AI never executes; it only proposes."""

    EXPERIMENT_PROPOSAL = "experiment_proposal"
    RUN_ANALYSIS = "run_analysis"


class AiOutcome(str, Enum):
    """What the deterministic validator did with the model's structured output."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNAVAILABLE = "unavailable"
