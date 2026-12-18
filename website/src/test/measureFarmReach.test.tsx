// The measure farm only measures rows within reach of the reader. Measured
// on a 3000-row transcript (desktop, real browser): the full sweep kept about
// 10% of a core busy for over a minute after opening and was still running at
// 70 s; rows the reader never comes near do not need a height yet.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import React from 'react'
import { MeasureFarm, FARM_TICK_MS } from '../hooks/virtualizer/MeasureFarm'

describe('MeasureFarm reach', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  const runCycle = () => {
    act(() => { vi.advanceTimersByTime(FARM_TICK_MS + 1) })
    act(() => { vi.advanceTimersByTime(32) })
  }

  it('measures rows in reach and stops at the edge, above and below', () => {
    const measured = new Set<number>()
    const record = vi.fn((index: number) => { measured.add(index); return true })
    // 40 rows, reader at 30; reach is rows 25..33.
    render(
      <MeasureFarm
        enabled
        count={40}
        originIndex={30}
        isMeasured={(i) => measured.has(i)}
        inReach={(i) => i >= 25 && i <= 33}
        keyAt={(i) => `k${i}`}
        record={record}
        renderItem={(i) => <span>row {i}</span>}
        scrollerEl={() => null}
        measureEl={() => 100}
      />,
    )
    for (let n = 0; n < 6; n++) runCycle()
    expect([...measured].sort((a, b) => a - b)).toEqual([25, 26, 27, 28, 29, 30, 31, 32, 33])
  })

  it('picks up rows as reach moves with the reader', () => {
    const measured = new Set<number>()
    const record = vi.fn((index: number) => { measured.add(index); return true })
    const props = {
      enabled: true,
      count: 40,
      isMeasured: (i: number) => measured.has(i),
      keyAt: (i: number) => `k${i}`,
      record,
      renderItem: (i: number) => <span>row {i}</span>,
      scrollerEl: () => null,
      measureEl: () => 100,
    }
    const { rerender } = render(<MeasureFarm {...props} originIndex={30} inReach={(i) => i >= 28 && i <= 31} />)
    for (let n = 0; n < 3; n++) runCycle()
    expect(measured.has(10)).toBe(false)
    rerender(<MeasureFarm {...props} originIndex={12} inReach={(i) => i >= 9 && i <= 13} />)
    for (let n = 0; n < 3; n++) runCycle()
    for (const i of [9, 10, 11, 12, 13]) expect(measured.has(i)).toBe(true)
    expect(measured.has(20)).toBe(false)
  })

  it('resumes past an edge when reach widens with the origin unchanged', () => {
    // The sweep keeps a cursor per leg. A leg that stopped at the edge of reach
    // must re-test that row, not step past it, or rows that come into reach
    // later without the origin moving are never measured.
    const measured = new Set<number>()
    const record = vi.fn((index: number) => { measured.add(index); return true })
    const props = {
      enabled: true,
      count: 40,
      originIndex: 20,
      isMeasured: (i: number) => measured.has(i),
      keyAt: (i: number) => `k${i}`,
      record,
      renderItem: (i: number) => <span>row {i}</span>,
      scrollerEl: () => null,
      measureEl: () => 100,
    }
    const { rerender } = render(<MeasureFarm {...props} inReach={(i) => i >= 18 && i <= 22} />)
    for (let n = 0; n < 3; n++) runCycle()
    expect([...measured].sort((a, b) => a - b)).toEqual([18, 19, 20, 21, 22])
    rerender(<MeasureFarm {...props} inReach={(i) => i >= 15 && i <= 25} />)
    for (let n = 0; n < 4; n++) runCycle()
    for (const i of [15, 16, 17, 23, 24, 25]) expect(measured.has(i)).toBe(true)
    expect(measured.has(14)).toBe(false)
    expect(measured.has(26)).toBe(false)
  })
})
