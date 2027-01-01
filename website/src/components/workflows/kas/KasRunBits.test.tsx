import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, renderHook, screen } from '@testing-library/react'

import { AgentTag, KasRunStatusIcon, KasStepGlyph, stepStatusLabel, useNow, useWithdrawStaleStop } from './KasRunBits'

const mark = (ui: React.ReactElement, attr: 'data-icon' | 'data-glyph') => {
  const svg = render(ui).container.querySelector('svg')
  return { name: svg?.getAttribute(attr), spins: svg?.classList.contains('motion-safe:animate-spin') }
}

describe('KasRunStatusIcon', () => {
  it.each([
    ['running', 'running', true],
    ['pausing', 'running', true],
    ['paused', 'paused', false],
    ['completed', 'completed', false],
    ['failed', 'failed', false],
    ['aborted', 'stopped', false],
    ['a state this page does not know', 'stopped', false],
  ])('shows %s as the %s icon', (display, name, spins) => {
    expect(mark(<KasRunStatusIcon display={display} />, 'data-icon')).toEqual({ name, spins })
  })

  it('shows a still warning while the run needs the person, whatever its state', () => {
    expect(mark(<KasRunStatusIcon display="running" attention />, 'data-icon')).toEqual({ name: 'warning', spins: false })
  })
})

describe('a step status', () => {
  it.each([
    ['running', 'running', 'Running', true],
    ['paused', 'paused', 'Paused', false],
    ['completed', 'completed', 'Completed', false],
    ['failed', 'failed', 'Failed', false],
    ['aborted', 'stopped', 'Stopped', false],
    ['skipped', 'skipped', 'Skipped', false],
    ['pending', 'pending', 'Pending', false],
    ['a status this page does not know', 'pending', 'Pending', false],
  ])('draws %s as the %s glyph and reads it as %s', (status, name, label, spins) => {
    expect(mark(<KasStepGlyph status={status} />, 'data-glyph')).toEqual({ name, spins })
    expect(stepStatusLabel(status)).toBe(label)
  })
})

describe('AgentTag', () => {
  it('names the agent of the step', () => {
    render(<AgentTag agent="wf-coder" />)
    expect(screen.getByTestId('kas-agent-tag')).toHaveTextContent('wf-coder')
  })
})

describe('useNow', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(10_000)
  })
  afterEach(() => vi.useRealTimers())

  it('ticks once a second while live, and stops with the run', () => {
    const { result, rerender } = renderHook(({ live }) => useNow(live), { initialProps: { live: true } })
    expect(result.current).toBe(10_000)
    act(() => vi.advanceTimersByTime(3_000))
    expect(result.current).toBe(13_000)
    rerender({ live: false })
    act(() => vi.advanceTimersByTime(5_000))
    expect(result.current).toBe(13_000)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('catches up at once when a run goes live again', () => {
    const { result, rerender } = renderHook(({ live }) => useNow(live), { initialProps: { live: false } })
    act(() => vi.advanceTimersByTime(7_000))
    expect(result.current).toBe(10_000)
    rerender({ live: true })
    expect(result.current).toBe(17_000)
  })
})

describe('useWithdrawStaleStop', () => {
  const setup = (asking: boolean) => {
    const withdraw = vi.fn()
    const view = renderHook(({ stoppable }) => useWithdrawStaleStop(stoppable, withdraw), { initialProps: { stoppable: true } })
    view.result.current.current = asking
    return { withdraw, ...view }
  }

  it('withdraws an open Stop confirm when the run ends under it', () => {
    const { withdraw, rerender } = setup(true)
    expect(withdraw).not.toHaveBeenCalled()
    rerender({ stoppable: false })
    expect(withdraw).toHaveBeenCalledTimes(1)
  })

  it('leaves any other confirm of the same dialog open', () => {
    const { withdraw, rerender } = setup(false)
    rerender({ stoppable: false })
    expect(withdraw).not.toHaveBeenCalled()
  })
})
