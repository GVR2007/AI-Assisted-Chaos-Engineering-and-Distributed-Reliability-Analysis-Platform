import { useEffect, useState } from 'react'

/**
 * Requests go to a prefixed path, not to `/`, which in development is the
 * dashboard's own page. The Vite dev server proxies this prefix to the
 * backend and strips it again; see `vite.config.ts`.
 */
export const DEFAULT_BASE_URL = '/api'

/** Give up rather than leave the UI on "connecting" forever. */
export const REQUEST_TIMEOUT_MS = 5000

export interface ServiceIdentity {
  service: string
  version: string
}

export type ServiceIdentityState =
  | { status: 'loading' }
  | { status: 'ready'; identity: ServiceIdentity }
  | { status: 'error'; message: string }

/** Narrow an untrusted JSON body; never trust the shape of external data. */
export function isServiceIdentity(value: unknown): value is ServiceIdentity {
  if (typeof value !== 'object' || value === null) {
    return false
  }
  const candidate = value as Record<string, unknown>
  return typeof candidate.service === 'string' && typeof candidate.version === 'string'
}

function describeFailure(error: unknown): string {
  if (error instanceof DOMException && error.name === 'AbortError') {
    return `Control plane did not respond within ${REQUEST_TIMEOUT_MS}ms`
  }
  if (error instanceof Error) {
    return error.message
  }
  return 'Unknown error'
}

/** Read the backend's service identity from its root endpoint. */
export function useServiceIdentity(baseUrl = DEFAULT_BASE_URL): ServiceIdentityState {
  const [state, setState] = useState<ServiceIdentityState>({ status: 'loading' })

  useEffect(() => {
    let cancelled = false
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)

    const load = async () => {
      try {
        const response = await fetch(`${baseUrl}/`, { signal: controller.signal })
        if (!response.ok) {
          throw new Error(`Backend responded ${response.status}`)
        }
        const payload: unknown = await response.json()
        if (!isServiceIdentity(payload)) {
          throw new Error('Backend returned an unrecognised identity payload')
        }
        if (!cancelled) {
          setState({ status: 'ready', identity: payload })
        }
      } catch (error) {
        if (!cancelled) {
          setState({ status: 'error', message: describeFailure(error) })
        }
      } finally {
        clearTimeout(timeout)
      }
    }

    void load()

    return () => {
      cancelled = true
      clearTimeout(timeout)
      controller.abort()
    }
  }, [baseUrl])

  return state
}
