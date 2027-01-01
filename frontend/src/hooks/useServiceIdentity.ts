import { useEffect, useState } from 'react'

export interface ServiceIdentity {
  service: string
  version: string
}

export type ServiceIdentityState =
  | { status: 'loading' }
  | { status: 'ready'; identity: ServiceIdentity }
  | { status: 'error'; message: string }

/** Read the backend's service identity from its root endpoint. */
export function useServiceIdentity(baseUrl = ''): ServiceIdentityState {
  const [state, setState] = useState<ServiceIdentityState>({ status: 'loading' })

  useEffect(() => {
    let cancelled = false

    const load = async () => {
      try {
        const response = await fetch(`${baseUrl}/`)
        if (!response.ok) {
          throw new Error(`Backend responded ${response.status}`)
        }
        const identity = (await response.json()) as ServiceIdentity
        if (!cancelled) {
          setState({ status: 'ready', identity })
        }
      } catch (error) {
        if (!cancelled) {
          const message = error instanceof Error ? error.message : 'Unknown error'
          setState({ status: 'error', message })
        }
      }
    }

    void load()
    return () => {
      cancelled = true
    }
  }, [baseUrl])

  return state
}
