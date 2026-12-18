import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { GraphLoading, SWEEP_AFTER_MS, type GraphLoadSteps } from '../pages/overview/memoryGraph/GraphLoading'

/** Three stages with the current one at *at*; plain ids stand in for names. */
function steps(at: 'read' | 'group', count?: string): GraphLoadSteps {
  const ids = ['read', 'group', 'save']
  const i = ids.indexOf(at)
  return {
    title: 'Title',
    current: at,
    stages: ids.map((id, j) => ({ id, label: id, state: j < i ? 'done' : j === i ? 'current' : 'todo', count: j === i ? count : undefined })),
  }
}

/** The drawn part of the one bar a reader can find: its fill or its sweep. */
const indicator = () => screen.getByRole('progressbar').firstElementChild as HTMLElement

describe('GraphLoading', () => {
  // Real timers come back after every test, also one that throws or times out.
  afterEach(() => { vi.useRealTimers() })

  it('shows an indeterminate bar named by the status line', async () => {
    render(<GraphLoading />)
    const bar = screen.getByRole('progressbar')
    // Indeterminate: the server reports no count, so the bar claims no value.
    expect(bar.hasAttribute('aria-valuenow')).toBe(false)
    const label = document.getElementById(bar.getAttribute('aria-labelledby') ?? '')
    expect(label).toBe(screen.getByRole('status'))
    await waitFor(() => expect(label!.textContent).not.toBe(''))
    expect(screen.getByRole('progressbar', { name: label!.textContent! })).toBe(bar)
  })

  it('mounts its status element empty and fills it a frame later, so a screen reader hears it', async () => {
    render(<GraphLoading progress={0.1} steps={steps('read', '12%')} />)
    const status = screen.getByRole('status')
    expect(status.textContent).toBe('')
    await waitFor(() => expect(status.textContent).toContain('Title'))
    expect(status.textContent).toContain('read')
  })

  it('announces a stage change and not a new count', async () => {
    const { rerender } = render(<GraphLoading progress={0.1} steps={steps('read', '12%')} />)
    const status = screen.getByRole('status')
    await waitFor(() => expect(status.textContent).not.toBe(''))
    const first = status.textContent
    rerender(<GraphLoading progress={0.2} steps={steps('read', '40%')} />)
    expect(status.textContent).toBe(first)
    expect(screen.getByTestId('memory-graph-build-count').textContent).toBe('40%')
    rerender(<GraphLoading progress={0.4} steps={steps('group')} />)
    expect(status.textContent).not.toBe(first)
    // The bar keeps its value for assistive technology.
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('40')
  })

  it('lists the stages under the one bar: done ones checked in words, the current one marked', () => {
    render(<GraphLoading progress={0.5} steps={steps('group')} />)
    const list = screen.getByTestId('memory-graph-build')
    expect(list.querySelector('[role="status"], [aria-live]')).toBeNull()
    const items = within(list).getAllByRole('listitem')
    expect(items.map(li => li.dataset.state)).toEqual(['done', 'current', 'todo'])
    expect(items[0].querySelector('.sr-only')?.textContent).not.toBeFalsy()
    expect(items[1].getAttribute('aria-current')).toBe('step')
    expect(screen.getAllByRole('progressbar')).toHaveLength(1)
  })

  it('fills the bar to the share it is given', () => {
    render(<GraphLoading progress={0.42} />)
    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuenow')).toBe('42')
    expect(bar.getAttribute('data-state')).toBe('loading')
  })

  it('glides the fill between shares and leaves the sweep as it is', () => {
    const { rerender } = render(<GraphLoading />)
    expect(indicator().classList.contains('ease-linear')).toBe(false)
    rerender(<GraphLoading progress={0.2} />)
    expect(indicator().classList.contains('ease-linear')).toBe(true)
    expect(indicator().classList.contains('duration-1000')).toBe(true)
    expect(indicator().classList.contains('duration-200')).toBe(false)
  })

  it('shows the empty track with no number, and sweeps only after the wait has had none for a while', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    render(<GraphLoading />)
    const bar = screen.getByRole('progressbar')
    // A progress bar with no value, its indicator not drawn.
    expect(bar.hasAttribute('aria-valuenow')).toBe(false)
    expect(indicator().classList.contains('hidden')).toBe(true)
    act(() => { vi.advanceTimersByTime(SWEEP_AFTER_MS - 1) })
    expect(indicator().classList.contains('hidden')).toBe(true)
    act(() => { vi.advanceTimersByTime(1) })
    expect(indicator().classList.contains('hidden')).toBe(false)
    expect(screen.getByRole('progressbar').dataset.sweeping).toBe('true')
  })

  it('goes from the empty track straight to the fill when a number comes first', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const { rerender } = render(<GraphLoading />)
    rerender(<GraphLoading progress={0.02} />)
    act(() => { vi.advanceTimersByTime(SWEEP_AFTER_MS * 2) })
    // One bar, the fill, shown at once: no sweep before, beside or after it.
    expect(screen.getAllByRole('progressbar')).toHaveLength(1)
    expect(document.querySelector('.animate-bar-enter')).toBeNull()
    expect(screen.queryByTestId('graph-loading-leaving')).toBeNull()
    expect(document.querySelector('[data-sweeping]')).toBeNull()
  })

  it('fades the sweep out before the fill shows when a share follows a sweep that had started', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const { rerender } = render(<GraphLoading />)
    act(() => { vi.advanceTimersByTime(SWEEP_AFTER_MS) })
    vi.useRealTimers()
    rerender(<GraphLoading progress={0.05} />)
    // One bar a reader can find: the fill, held hidden until the sweep is gone.
    const bar = screen.getByRole('progressbar')
    expect(bar.getAttribute('aria-valuenow')).toBe('5')
    expect(bar.parentElement!.className).toContain('animate-bar-enter')
    const leaving = screen.getByTestId('graph-loading-leaving')
    expect(leaving.getAttribute('aria-hidden')).toBe('true')
    // The leaving bar is the sweep, a bar with no value, inside the hidden box.
    const leavingBar = leaving.querySelector('[role="progressbar"]')
    expect(leavingBar).not.toBeNull()
    expect(leavingBar!.hasAttribute('aria-valuenow')).toBe(false)
    expect(leaving.className).toContain('animate-bar-leave')
    fireEvent.animationEnd(leaving)
    expect(screen.queryByTestId('graph-loading-leaving')).toBeNull()
  })

  it('shows the fill at once when the wait starts with a share', () => {
    render(<GraphLoading progress={0} />)
    expect(document.querySelector('.animate-bar-enter')).toBeNull()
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
