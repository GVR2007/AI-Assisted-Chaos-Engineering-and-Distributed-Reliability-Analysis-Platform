import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'

import { StatusBadge, type ExperimentStatus } from './StatusBadge'

describe('StatusBadge', () => {
  test('renders the status text when no label is given', () => {
    // Arrange / Act
    render(<StatusBadge status="running" />)

    // Assert
    expect(screen.getByRole('status')).toHaveTextContent('running')
  })

  test('prefers an explicit label over the raw status', () => {
    // Arrange / Act
    render(<StatusBadge status="running" label="Injecting fault" />)

    // Assert
    expect(screen.getByRole('status')).toHaveTextContent('Injecting fault')
  })

  test.each<[ExperimentStatus, string]>([
    ['pending', 'neutral'],
    ['running', 'active'],
    ['succeeded', 'positive'],
    ['failed', 'negative'],
    ['aborted', 'warning'],
  ])('maps %s to the %s tone', (status, tone) => {
    // Arrange / Act
    render(<StatusBadge status={status} />)

    // Assert
    expect(screen.getByRole('status')).toHaveAttribute('data-tone', tone)
  })
})
