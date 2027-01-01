"""Core chaos platform schema.

Creates every table the platform stores: experiment, hypothesis, fault, run,
stage, injection ledger, safety event, telemetry reference, target lease,
policy snapshot and AI audit record.

Enum columns are length-checked VARCHARs with CHECK constraints rather than
native Postgres ENUM types, so a downgrade leaves nothing behind and the next
upgrade starts from a genuinely empty database.

Revision ID: 0001_core_schema
Revises: nothing
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001_core_schema'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('experiment',
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('environment', sa.String(length=64), nullable=False),
    sa.Column('status', sa.Enum('draft', 'ready', 'archived', name='experiment_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('created_by', sa.String(length=128), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_experiment')),
    sa.UniqueConstraint('name', name=op.f('uq_experiment_name'))
    )
    op.create_table('policy_snapshot',
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('checksum', sa.String(length=64), nullable=False),
    sa.Column('document', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_policy_snapshot')),
    sa.UniqueConstraint('name', 'checksum', name='uq_policy_snapshot_name_checksum')
    )
    op.create_index(op.f('ix_policy_snapshot_checksum'), 'policy_snapshot', ['checksum'], unique=False)
    op.create_table('fault',
    sa.Column('experiment_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.Enum('service_termination', 'temporary_unavailability', 'network_latency', 'connection_interruption', 'cpu_contention', 'memory_contention', name='fault_kind', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('target', sa.String(length=200), nullable=False),
    sa.Column('severity', sa.Integer(), nullable=False),
    sa.Column('duration_seconds', sa.Integer(), nullable=False),
    sa.Column('parameters', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('duration_seconds >= 60', name=op.f('ck_fault_duration_at_least_minimum')),
    sa.CheckConstraint('severity BETWEEN 1 AND 5', name=op.f('ck_fault_severity_in_range')),
    sa.ForeignKeyConstraint(['experiment_id'], ['experiment.id'], name=op.f('fk_fault_experiment_id_experiment'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fault'))
    )
    op.create_index(op.f('ix_fault_experiment_id'), 'fault', ['experiment_id'], unique=False)
    op.create_index(op.f('ix_fault_target'), 'fault', ['target'], unique=False)
    op.create_table('hypothesis',
    sa.Column('experiment_id', sa.Uuid(), nullable=False),
    sa.Column('statement', sa.Text(), nullable=False),
    sa.Column('metric', sa.Enum('availability', 'error_rate', 'p95_latency_ms', 'throughput_rps', 'recovery_seconds', name='hypothesis_metric', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('comparison', sa.Enum('lt', 'lte', 'gt', 'gte', name='comparison_operator', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('threshold', sa.Float(), nullable=False),
    sa.Column('target_service', sa.String(length=200), nullable=True),
    sa.Column('window_seconds', sa.Integer(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('window_seconds > 0', name=op.f('ck_hypothesis_window_seconds_positive')),
    sa.ForeignKeyConstraint(['experiment_id'], ['experiment.id'], name=op.f('fk_hypothesis_experiment_id_experiment'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_hypothesis'))
    )
    op.create_index(op.f('ix_hypothesis_experiment_id'), 'hypothesis', ['experiment_id'], unique=False)
    op.create_table('run',
    sa.Column('experiment_id', sa.Uuid(), nullable=False),
    sa.Column('policy_snapshot_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'running', 'completed', 'aborted', 'failed', name='run_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('verdict', sa.Enum('satisfied', 'violated', 'inconclusive', name='run_verdict', native_enum=False, create_constraint=True), nullable=True),
    sa.Column('requested_by', sa.String(length=128), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('abort_reason', sa.Text(), nullable=True),
    sa.Column('load_profile', sa.String(length=64), nullable=False),
    sa.Column('generator_version', sa.String(length=64), nullable=False),
    sa.Column('image_digests', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('ai_model_id', sa.String(length=128), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['experiment_id'], ['experiment.id'], name=op.f('fk_run_experiment_id_experiment'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['policy_snapshot_id'], ['policy_snapshot.id'], name=op.f('fk_run_policy_snapshot_id_policy_snapshot'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_run'))
    )
    op.create_index(op.f('ix_run_experiment_id'), 'run', ['experiment_id'], unique=False)
    op.create_index(op.f('ix_run_policy_snapshot_id'), 'run', ['policy_snapshot_id'], unique=False)
    op.create_index(op.f('ix_run_status'), 'run', ['status'], unique=False)
    op.create_table('ai_audit_record',
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('purpose', sa.Enum('experiment_proposal', 'run_analysis', name='ai_purpose', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('outcome', sa.Enum('accepted', 'rejected', 'unavailable', name='ai_outcome', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('model_id', sa.String(length=128), nullable=False),
    sa.Column('prompt', sa.Text(), nullable=False),
    sa.Column('response', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('rejection_reason', sa.Text(), nullable=True),
    sa.Column('latency_ms', sa.Integer(), nullable=False),
    sa.Column('input_tokens', sa.Integer(), nullable=False),
    sa.Column('output_tokens', sa.Integer(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('input_tokens >= 0', name=op.f('ck_ai_audit_record_input_tokens_not_negative')),
    sa.CheckConstraint('latency_ms >= 0', name=op.f('ck_ai_audit_record_latency_not_negative')),
    sa.CheckConstraint('output_tokens >= 0', name=op.f('ck_ai_audit_record_output_tokens_not_negative')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_ai_audit_record_run_id_run'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_audit_record'))
    )
    op.create_index(op.f('ix_ai_audit_record_run_id'), 'ai_audit_record', ['run_id'], unique=False)
    op.create_table('safety_event',
    sa.Column('run_id', sa.Uuid(), nullable=True),
    sa.Column('kind', sa.Enum('policy_refusal', 'lease_refusal', 'lease_acquired', 'lease_released', 'guard_breach', 'automatic_abort', 'emergency_stop', 'restore_failure', 'control_action', name='safety_event_kind', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('severity', sa.Enum('info', 'warning', 'critical', name='safety_event_severity', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('source', sa.Enum('orchestrator', 'control_plane', name='safety_event_source', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('actor', sa.String(length=128), nullable=False),
    sa.Column('summary', sa.String(length=500), nullable=False),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('target', sa.String(length=200), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(actor) <> ''", name=op.f('ck_safety_event_actor_not_blank')),
    sa.CheckConstraint("btrim(summary) <> ''", name=op.f('ck_safety_event_summary_not_blank')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_safety_event_run_id_run'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_safety_event'))
    )
    op.create_index(op.f('ix_safety_event_kind'), 'safety_event', ['kind'], unique=False)
    op.create_index(op.f('ix_safety_event_run_id'), 'safety_event', ['run_id'], unique=False)
    op.create_table('stage',
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.Enum('preparation', 'baseline', 'fault', 'termination', 'recovery', name='stage_kind', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'running', 'completed', 'failed', 'skipped', name='stage_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('planned_duration_seconds', sa.Integer(), nullable=False),
    sa.Column('settle_delay_seconds', sa.Integer(), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('planned_duration_seconds >= 60', name=op.f('ck_stage_planned_duration_at_least_minimum')),
    sa.CheckConstraint('settle_delay_seconds >= 0', name=op.f('ck_stage_settle_delay_not_negative')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_stage_run_id_run'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stage')),
    sa.UniqueConstraint('run_id', 'sequence', name='uq_stage_run_id_sequence')
    )
    op.create_index(op.f('ix_stage_run_id'), 'stage', ['run_id'], unique=False)
    op.create_table('target_lease',
    sa.Column('target', sa.String(length=200), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('experiment_id', sa.Uuid(), nullable=False),
    sa.Column('state', sa.Enum('active', 'released', 'expired', name='lease_state', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('holder', sa.String(length=128), nullable=False),
    sa.Column('acquired_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['experiment_id'], ['experiment.id'], name=op.f('fk_target_lease_experiment_id_experiment'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_target_lease_run_id_run'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_target_lease'))
    )
    op.create_index(op.f('ix_target_lease_experiment_id'), 'target_lease', ['experiment_id'], unique=False)
    op.create_index(op.f('ix_target_lease_run_id'), 'target_lease', ['run_id'], unique=False)
    op.create_index('uq_target_lease_active_target', 'target_lease', ['target'], unique=True, postgresql_where=sa.text('released_at IS NULL'))
    op.create_table('injection_ledger_entry',
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('fault_id', sa.Uuid(), nullable=False),
    sa.Column('stage_id', sa.Uuid(), nullable=True),
    sa.Column('adapter', sa.String(length=64), nullable=False),
    sa.Column('target', sa.String(length=200), nullable=False),
    sa.Column('state', sa.Enum('pending', 'injected', 'restored', 'restore_failed', 'orphaned', name='injection_state', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('forward_operation', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('inverse_operation', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('pre_injection_state', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('actor', sa.String(length=128), nullable=False),
    sa.Column('injected_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('restored_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('restore_error', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("jsonb_typeof(inverse_operation) = 'object'", name=op.f('ck_injection_ledger_entry_inverse_operation_is_an_object')),
    sa.CheckConstraint("jsonb_typeof(pre_injection_state) = 'object'", name=op.f('ck_injection_ledger_entry_pre_injection_state_is_an_object')),
    sa.ForeignKeyConstraint(['fault_id'], ['fault.id'], name=op.f('fk_injection_ledger_entry_fault_id_fault'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_injection_ledger_entry_run_id_run'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['stage_id'], ['stage.id'], name=op.f('fk_injection_ledger_entry_stage_id_stage'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_injection_ledger_entry'))
    )
    op.create_index(op.f('ix_injection_ledger_entry_fault_id'), 'injection_ledger_entry', ['fault_id'], unique=False)
    op.create_index(op.f('ix_injection_ledger_entry_run_id'), 'injection_ledger_entry', ['run_id'], unique=False)
    op.create_index(op.f('ix_injection_ledger_entry_stage_id'), 'injection_ledger_entry', ['stage_id'], unique=False)
    op.create_index(op.f('ix_injection_ledger_entry_state'), 'injection_ledger_entry', ['state'], unique=False)
    op.create_index(op.f('ix_injection_ledger_entry_target'), 'injection_ledger_entry', ['target'], unique=False)
    op.create_table('telemetry_reference',
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('stage_id', sa.Uuid(), nullable=True),
    sa.Column('kind', sa.Enum('metric_series', 'trace', 'log', name='telemetry_kind', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('backend', sa.Enum('prometheus', 'tempo', 'loki', name='telemetry_backend', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('service', sa.String(length=200), nullable=True),
    sa.Column('query', sa.Text(), nullable=False),
    sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('window_end', sa.DateTime(timezone=True), nullable=False),
    sa.Column('sample', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('retention_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('window_end >= window_start', name=op.f('ck_telemetry_reference_window_ordered')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_telemetry_reference_run_id_run'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['stage_id'], ['stage.id'], name=op.f('fk_telemetry_reference_stage_id_stage'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_telemetry_reference'))
    )
    op.create_index(op.f('ix_telemetry_reference_run_id'), 'telemetry_reference', ['run_id'], unique=False)
    op.create_index(op.f('ix_telemetry_reference_service'), 'telemetry_reference', ['service'], unique=False)
    op.create_index(op.f('ix_telemetry_reference_stage_id'), 'telemetry_reference', ['stage_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_telemetry_reference_stage_id'), table_name='telemetry_reference')
    op.drop_index(op.f('ix_telemetry_reference_service'), table_name='telemetry_reference')
    op.drop_index(op.f('ix_telemetry_reference_run_id'), table_name='telemetry_reference')
    op.drop_table('telemetry_reference')
    op.drop_index(op.f('ix_injection_ledger_entry_target'), table_name='injection_ledger_entry')
    op.drop_index(op.f('ix_injection_ledger_entry_state'), table_name='injection_ledger_entry')
    op.drop_index(op.f('ix_injection_ledger_entry_stage_id'), table_name='injection_ledger_entry')
    op.drop_index(op.f('ix_injection_ledger_entry_run_id'), table_name='injection_ledger_entry')
    op.drop_index(op.f('ix_injection_ledger_entry_fault_id'), table_name='injection_ledger_entry')
    op.drop_table('injection_ledger_entry')
    op.drop_index('uq_target_lease_active_target', table_name='target_lease', postgresql_where=sa.text('released_at IS NULL'))
    op.drop_index(op.f('ix_target_lease_run_id'), table_name='target_lease')
    op.drop_index(op.f('ix_target_lease_experiment_id'), table_name='target_lease')
    op.drop_table('target_lease')
    op.drop_index(op.f('ix_stage_run_id'), table_name='stage')
    op.drop_table('stage')
    op.drop_index(op.f('ix_safety_event_run_id'), table_name='safety_event')
    op.drop_index(op.f('ix_safety_event_kind'), table_name='safety_event')
    op.drop_table('safety_event')
    op.drop_index(op.f('ix_ai_audit_record_run_id'), table_name='ai_audit_record')
    op.drop_table('ai_audit_record')
    op.drop_index(op.f('ix_run_status'), table_name='run')
    op.drop_index(op.f('ix_run_policy_snapshot_id'), table_name='run')
    op.drop_index(op.f('ix_run_experiment_id'), table_name='run')
    op.drop_table('run')
    op.drop_index(op.f('ix_hypothesis_experiment_id'), table_name='hypothesis')
    op.drop_table('hypothesis')
    op.drop_index(op.f('ix_fault_target'), table_name='fault')
    op.drop_index(op.f('ix_fault_experiment_id'), table_name='fault')
    op.drop_table('fault')
    op.drop_index(op.f('ix_policy_snapshot_checksum'), table_name='policy_snapshot')
    op.drop_table('policy_snapshot')
    op.drop_table('experiment')
