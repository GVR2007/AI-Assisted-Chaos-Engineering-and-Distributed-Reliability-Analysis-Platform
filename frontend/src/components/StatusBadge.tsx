/** Experiment lifecycle states the dashboard can render. */
export type ExperimentStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'aborted'

const TONE_BY_STATUS: Record<ExperimentStatus, string> = {
  pending: 'neutral',
  running: 'active',
  succeeded: 'positive',
  failed: 'negative',
  aborted: 'warning',
}

export interface StatusBadgeProps {
  status: ExperimentStatus
  label?: string
}

/** A small badge naming an experiment's current state. */
export function StatusBadge({ status, label }: StatusBadgeProps) {
  const tone = TONE_BY_STATUS[status]
  return (
    <span className={`status-badge status-badge--${tone}`} data-tone={tone} role="status">
      {label ?? status}
    </span>
  )
}
