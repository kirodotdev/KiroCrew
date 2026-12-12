/**
 * "How approvals work" with motion on: Play steps through a case on its own,
 * one step after each settle, and the figure moves its parts through Framer
 * Motion's `animate()`. `animate` is replaced by one that lands each tween at
 * once, so the test checks what the figure draws, not how long a tween takes;
 * the dwell between steps runs on fake timers.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

const tweens: { from: number; to: number }[] = []

vi.mock('framer-motion', async importOriginal => ({
  ...(await importOriginal<typeof import('framer-motion')>()),
  useReducedMotion: () => false,
  animate: (from: number, to: number, options: { onUpdate?: (v: number) => void; onComplete?: () => void }) => {
    tweens.push({ from, to })
    options.onUpdate?.((from + to) / 2)
    options.onUpdate?.(to)
    options.onComplete?.()
    return { stop: () => {} }
  },
}))

import { ApprovalFlowSection } from './SecurityPanelApprovalFlow'

const stage = () => screen.getByRole('slider')

beforeEach(() => {
  tweens.length = 0
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('ApprovalFlowSection with motion', () => {
  it('Play from the start walks every step of the case and stops at the result', () => {
    const { container } = renderWithProviders(<ApprovalFlowSection />)
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }))
    expect(stage().getAttribute('aria-valuenow')).toBe('0')
    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(screen.getByRole('button', { name: 'Pause' }).getAttribute('aria-pressed')).toBe('true')
    // Case 1 has five steps; each waits out the dwell after the figure settles.
    for (let n = 1; n <= 5; n++) {
      act(() => { vi.advanceTimersByTime(700) })
      expect(stage().getAttribute('aria-valuenow')).toBe(String(n))
    }
    act(() => { vi.advanceTimersByTime(700) })
    expect(screen.getByRole('button', { name: 'Play' }).getAttribute('aria-pressed')).toBe('false')
    expect(stage().getAttribute('aria-valuetext')).toBe('runs · decided by User rule')
    // The ball rolled (a path tween) and the parts moved (0 -> 1 tweens).
    expect(tweens.some(t => t.from === 0 && t.to > 1)).toBe(true)
    expect(tweens.some(t => t.from === 0 && t.to === 1)).toBe(true)
    const ball = container.querySelector('.pa-figure [data-ball]')
    expect(ball?.getAttribute('transform')).toMatch(/^translate\(/)
    expect(ball?.getAttribute('transform')).not.toBe('translate(0 0)')
  })

  it('a step forward animates; a step back jumps without a tween', () => {
    renderWithProviders(<ApprovalFlowSection />)
    fireEvent.keyDown(stage(), { key: 'Home' })
    fireEvent.keyDown(stage(), { key: 'ArrowRight' })
    fireEvent.keyDown(stage(), { key: 'ArrowRight' })
    expect(stage().getAttribute('aria-valuenow')).toBe('2')
    const before = tweens.length
    expect(before).toBeGreaterThan(0)
    fireEvent.keyDown(stage(), { key: 'ArrowLeft' })
    expect(stage().getAttribute('aria-valuenow')).toBe('1')
    expect(tweens.length).toBe(before)
  })

  it('Pause stops the walk where it is', () => {
    renderWithProviders(<ApprovalFlowSection />)
    fireEvent.keyDown(stage(), { key: '2' })
    // Picking a case plays it from the start.
    act(() => { vi.advanceTimersByTime(700) })
    expect(stage().getAttribute('aria-valuenow')).toBe('1')
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
    act(() => { vi.advanceTimersByTime(5000) })
    expect(stage().getAttribute('aria-valuenow')).toBe('1')
  })

  it('pointing at a part names it in the readout while paused', () => {
    const { container } = renderWithProviders(<ApprovalFlowSection />)
    const beam = container.querySelector('.pa-figure [data-part="beam"]') as Element
    fireEvent.pointerOver(beam)
    expect(stage().getAttribute('aria-valuetext')).toBe('Merge beam · the strictest pin wins')
    fireEvent.pointerLeave(container.querySelector('.pa-figure') as Element)
    expect(stage().getAttribute('aria-valuetext')).toBe('runs · decided by User rule')
  })
})
