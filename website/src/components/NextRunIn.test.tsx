import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { Profiler } from 'react'
import { NextRunIn, fmtNextRunIn } from './NextRunIn'
import { __resetSecondClockForTests } from '../hooks/useSecondClock'

const T0 = Date.UTC(2026, 10, 3, 12, 0, 0)
const IN_52M = T0 / 1000 + 52 * 60 + 30

describe('fmtNextRunIn', () => {
  it('words a future run as an offset from the given clock reading', () => {
    expect(fmtNextRunIn(IN_52M, T0)).toBe('in 52m')
    expect(fmtNextRunIn(IN_52M, T0 + 60_000)).toBe('in 51m')
  })

  it('rounds an offset of an hour or more to the nearest unit, and keeps whole minutes', () => {
    const at = (secs: number) => fmtNextRunIn(T0 / 1000 + secs, T0)
    expect(at(2 * 86400 + 23 * 3600)).toBe('in 3d')
    expect(at(2 * 86400 + 11 * 3600)).toBe('in 2d')
    expect(at(23 * 3600 + 40 * 60)).toBe('in 1d')
    expect(at(2 * 3600 + 59 * 60)).toBe('in 3h')
    expect(at(59 * 60 + 40)).toBe('in 59m')
  })

  it('says now once the run is due, and a dash when there is none', () => {
    expect(fmtNextRunIn(IN_52M, IN_52M * 1000)).toBe('now')
    expect(fmtNextRunIn(IN_52M, IN_52M * 1000 + 5000)).toBe('now')
    expect(fmtNextRunIn(null, T0)).toBe('—')
    expect(fmtNextRunIn(undefined, T0)).toBe('—')
  })
})

describe('NextRunIn', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(T0)
    __resetSecondClockForTests()
  })

  afterEach(() => {
    vi.useRealTimers()
    __resetSecondClockForTests()
  })

  it('counts down as the clock moves, re-rendering only when the wording changes', () => {
    let renders = 0
    render(
      <Profiler id="next-run" onRender={() => { renders += 1 }}>
        <NextRunIn ts={IN_52M} />
      </Profiler>,
    )
    expect(screen.getByText('in 52m')).toBeInTheDocument()
    const mounted = renders

    // 29 seconds on, the run is still 52 whole minutes away: no new render.
    act(() => { vi.advanceTimersByTime(29_000) })
    expect(screen.getByText('in 52m')).toBeInTheDocument()
    expect(renders).toBe(mounted)

    act(() => { vi.advanceTimersByTime(31_000) })
    expect(screen.getByText('in 51m')).toBeInTheDocument()
    expect(renders).toBe(mounted + 1)
  })

  it('says now when the run comes due while the page is open', () => {
    render(<NextRunIn ts={T0 / 1000 + 2} />)
    expect(screen.queryByText('now')).toBeNull()

    act(() => { vi.advanceTimersByTime(2000) })
    expect(screen.getByText('now')).toBeInTheDocument()
  })

  it('stops the clock when the cell unmounts', () => {
    const { unmount } = render(<NextRunIn ts={IN_52M} />)
    expect(vi.getTimerCount()).toBe(1)

    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})
