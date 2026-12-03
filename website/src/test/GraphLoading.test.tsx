import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { GraphLoading } from '../pages/overview/memoryGraph/GraphLoading'

describe('GraphLoading', () => {
  it('shows an indeterminate bar named by the status line', () => {
    render(<GraphLoading />)
    const bar = screen.getByRole('progressbar')
    // Indeterminate: the server reports no count, so the bar claims no value.
    expect(bar.hasAttribute('aria-valuenow')).toBe(false)
    const label = document.getElementById(bar.getAttribute('aria-labelledby') ?? '')
    expect(label).toBe(screen.getByRole('status'))
    expect(screen.getByRole('progressbar', { name: label!.textContent! })).toBe(bar)
  })
})
