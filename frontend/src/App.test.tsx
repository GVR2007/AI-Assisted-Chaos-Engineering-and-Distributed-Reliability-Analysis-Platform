import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'

import { App } from './App'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('App', () => {
  test('shows a connecting message while the identity loads', () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))

    // Act
    render(<App />)

    // Assert
    expect(screen.getByText(/connecting to the control plane/i)).toBeInTheDocument()
  })

  test('shows the service identity once it loads', async () => {
    // Arrange
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({ service: 'chaos-platform', version: '0.1.0' }),
      })),
    )

    // Act
    render(<App />)

    // Assert
    expect(await screen.findByText('chaos-platform v0.1.0')).toBeInTheDocument()
  })

  test('shows an alert when the control plane is unreachable', async () => {
    // Arrange
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('Network down') }))

    // Act
    render(<App />)

    // Assert
    expect(await screen.findByRole('alert')).toHaveTextContent('Network down')
  })
})
