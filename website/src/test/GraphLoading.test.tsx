import { fireEvent, render, screen } from '@testing-library/react'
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

  it('fills the bar to the share it is given', () => {
    render(<GraphLoading progress={0.42} />)
    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuenow')).toBe('42')
    expect(bar.getAttribute('data-state')).toBe('loading')
  })

  it('glides the fill between shares and leaves the sweep as it is', () => {
    const { rerender } = render(<GraphLoading />)
    expect(screen.getByRole('progressbar').className).not.toContain('ease-linear')
    rerender(<GraphLoading progress={0.2} />)
    expect(screen.getByRole('progressbar').className).toContain('[&>*]:ease-linear')
  })

  it('fades the sweep out before the fill shows when a share follows the sweep', () => {
    const { rerender } = render(<GraphLoading />)
    rerender(<GraphLoading progress={0.05} />)
    // One bar a reader can find: the fill, held hidden until the sweep is gone.
    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuenow')).toBe('5')
    expect(bar.className).toContain('animate-bar-enter')
    const leaving = screen.getByTestId('graph-loading-leaving')
    expect(leaving.getAttribute('aria-hidden')).toBe('true')
    expect(leaving.hasAttribute('aria-valuenow')).toBe(false)
    expect(leaving.className).toContain('animate-bar-leave')
    fireEvent.animationEnd(leaving)
    expect(screen.queryByTestId('graph-loading-leaving')).toBeNull()
  })

  it('shows the fill at once when the wait starts with a share', () => {
    render(<GraphLoading progress={0} />)
    expect(screen.getByRole('progressbar').className).not.toContain('animate-bar-enter')
    expect(screen.queryByTestId('graph-loading-leaving')).toBeNull()
  })

  it('never lowers the bar when a smaller share follows a larger one', () => {
    const { rerender } = render(<GraphLoading progress={0.6} />)
    rerender(<GraphLoading progress={0.1} />)
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('60')
    // A poll with no share keeps the fill instead of going back to the sweep.
    rerender(<GraphLoading />)
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('60')
    rerender(<GraphLoading progress={0.75} />)
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('75')
  })
})
