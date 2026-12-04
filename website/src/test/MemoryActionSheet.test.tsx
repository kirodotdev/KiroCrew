import { describe, expect, it } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { MemoryActionSheet } from '../pages/overview/memoryPage/MemoryActionSheet'

describe('the phone action sheet title', () => {
  it('wraps a long store name, breaking it anywhere, instead of cutting it', () => {
    renderWithProviders(<MemoryActionSheet title={'x'.repeat(40)} groups={[]} onClose={() => {}} />)
    const title = screen.getByRole('heading', { level: 3 })
    expect(title).not.toHaveClass('truncate')
    expect(title).toHaveClass('[overflow-wrap:anywhere]')
  })
})
