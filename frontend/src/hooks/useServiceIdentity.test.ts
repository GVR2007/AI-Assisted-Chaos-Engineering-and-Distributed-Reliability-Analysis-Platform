import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'

import {
  DEFAULT_BASE_URL,
  REQUEST_TIMEOUT_MS,
  isServiceIdentity,
  useServiceIdentity,
  type ServiceIdentity,
} from './useServiceIdentity'

const IDENTITY: ServiceIdentity = { service: 'chaos-platform', version: '0.1.0' }

function jsonResponse(body: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('isServiceIdentity', () => {
  test.each([
    ['a well-formed identity', IDENTITY, true],
    ['an empty object', {}, false],
    ['null', null, false],
    ['a string', 'chaos-platform', false],
    ['a non-string service', { service: 1, version: '0.1.0' }, false],
    ['a non-string version', { service: 'chaos-platform', version: 1 }, false],
    ['a nested object for service', { service: {}, version: '0.1.0' }, false],
  ])('returns %s -> %s', (_name, value, expected) => {
    expect(isServiceIdentity(value)).toBe(expected)
  })
})

describe('useServiceIdentity request target', () => {
  test('requests the prefixed path that the dev proxy forwards', async () => {
    // Arrange
    const fetchMock = vi.fn(async (_url: string) => jsonResponse(IDENTITY))
    vi.stubGlobal('fetch', fetchMock)

    // Act
    renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    expect(fetchMock.mock.calls[0][0]).toBe(`${DEFAULT_BASE_URL}/`)
  })

  test('honours an explicit base URL', async () => {
    // Arrange
    const fetchMock = vi.fn(async (_url: string) => jsonResponse(IDENTITY))
    vi.stubGlobal('fetch', fetchMock)

    // Act
    renderHook(() => useServiceIdentity('/elsewhere'))

    // Assert
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    expect(fetchMock.mock.calls[0][0]).toBe('/elsewhere/')
  })
})

describe('useServiceIdentity', () => {
  test('starts in the loading state', () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    expect(result.current.status).toBe('loading')
  })

  test('returns the identity when the backend responds', async () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(IDENTITY)))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current).toEqual({ status: 'ready', identity: IDENTITY })
  })

  test('reports an error when the backend returns a failure status', async () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({}, 503)))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current).toEqual({ status: 'error', message: 'Backend responded 503' })
  })

  test.each([
    ['an empty object', {}],
    ['null', null],
    ['a renamed field', { name: 'chaos-platform', version: '0.1.0' }],
  ])('rejects a 200 response carrying %s instead of trusting it', async (_name, body) => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(body)))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current).toEqual({
      status: 'error',
      message: 'Backend returned an unrecognised identity payload',
    })
  })

  test('reports an error when the request itself rejects', async () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('Network down') }))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current).toEqual({ status: 'error', message: 'Network down' })
  })

  test('reports a generic message when the rejection is not an Error', async () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => { throw 'boom' }))

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current).toEqual({ status: 'error', message: 'Unknown error' })
  })
})

describe('useServiceIdentity timeout', () => {
  test('gives up when the control plane never responds', async () => {
    // Arrange: a fetch that only settles when its signal aborts.
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init: { signal: AbortSignal }) =>
          new Promise((_resolve, reject) => {
            init.signal.addEventListener('abort', () =>
              reject(new DOMException('Aborted', 'AbortError')),
            )
          }),
      ),
    )

    // Act
    const { result } = renderHook(() => useServiceIdentity())
    expect(result.current.status).toBe('loading')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS)
    })

    // Assert
    expect(result.current).toEqual({
      status: 'error',
      message: `Control plane did not respond within ${REQUEST_TIMEOUT_MS}ms`,
    })
  })
})

describe('useServiceIdentity staleness', () => {
  test('ignores a slow response from a base URL that is no longer current', async () => {
    // Arrange: hold each request open so we control the resolution order.
    const pending = new Map<string, (body: ServiceIdentity) => void>()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (url: string) =>
          new Promise((resolve) => {
            pending.set(url, (body) => resolve(jsonResponse(body)))
          }),
      ),
    )
    const newIdentity: ServiceIdentity = { service: 'new-service', version: '2.0.0' }
    const staleIdentity: ServiceIdentity = { service: 'stale-service', version: '1.0.0' }

    // Act: switch base URL, then let the NEW request win and the OLD one land late.
    const { result, rerender } = renderHook(({ base }) => useServiceIdentity(base), {
      initialProps: { base: '/old' },
    })
    rerender({ base: '/new' })

    pending.get('/new/')!(newIdentity)
    await waitFor(() => expect(result.current.status).toBe('ready'))

    pending.get('/old/')!(staleIdentity)
    // Let the stale response run its full chain (fetch -> json -> setState)
    // so that an unguarded write would land before the assertion below.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })

    // Assert: the stale response must not overwrite the current one.
    expect(result.current).toEqual({ status: 'ready', identity: newIdentity })
  })
})
