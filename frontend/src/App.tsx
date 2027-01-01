import { StatusBadge } from './components/StatusBadge'
import { useServiceIdentity } from './hooks/useServiceIdentity'

/** Application shell. Real views arrive with task 36 onward. */
export function App() {
  const identity = useServiceIdentity()

  return (
    <main>
      <h1>Chaos Platform</h1>
      {identity.status === 'loading' && <p>Connecting to the control plane…</p>}
      {identity.status === 'error' && <p role="alert">{identity.message}</p>}
      {identity.status === 'ready' && (
        <p>
          {identity.identity.service} v{identity.identity.version}
        </p>
      )}
      <StatusBadge status="pending" />
    </main>
  )
}
