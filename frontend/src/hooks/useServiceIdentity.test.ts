import { renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'

import { useServiceIdentity } from './useServiceIdentity'

afterEach(() => {
  vi.unstubAllGlobals()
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
    const identity = { service: 'chaos-platform', version: '0.1.0' }
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 200, json: async () => identity })),
    )

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current).toEqual({ status: 'ready', identity })
  })

  test('reports an error when the backend returns a failure status', async () => {
    // Arrange
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })),
    )

    // Act
    const { result } = renderHook(() => useServiceIdentity())

    // Assert
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current).toEqual({ status: 'error', message: 'Backend responded 503' })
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

describe('useServiceIdentity cancellation', () => {
  test('does not set ready state after the hook unmounts', async () => {
    // Arrange
    let resolveFetch: (value: unknown) => void = () => {}
    const pending = new Promise((resolve) => {
      resolveFetch = resolve
    })
    vi.stubGlobal('fetch', vi.fn(() => pending))

    // Act
    const { result, unmount } = renderHook(() => useServiceIdentity())
    unmount()
    resolveFetch({
      ok: true,
      status: 200,
      json: async () => ({ service: 'chaos-platform', version: '0.1.0' }),
    })
    await pending

    // Assert
    expect(result.current.status).toBe('loading')
  })

  test('does not set error state after the hook unmounts', async () => {
    // Arrange
    let rejectFetch: (reason: unknown) => void = () => {}
    const pending = new Promise((_resolve, reject) => {
      rejectFetch = reject
    })
    vi.stubGlobal('fetch', vi.fn(() => pending))

    // Act
    const { result, unmount } = renderHook(() => useServiceIdentity())
    unmount()
    rejectFetch(new Error('Network down'))
    await pending.catch(() => undefined)

    // Assert
    expect(result.current.status).toBe('loading')
  })
})
