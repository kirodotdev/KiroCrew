// Guards for the off-screen measure farm: the idle sweep that converts
// estimate-height rows into measured rows so no height correction ever lands
// under the reader's finger (measured: ~180 content-anchored jumps in a 12s
// 390px back-scroll on an unmeasured transcript, 0 once measured).

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, renderHook, act } from '@testing-library/react'
import React from 'react'

import { MeasureFarm, FARM_IDLE_MS, FARM_TICK_MS } from '../hooks/virtualizer/MeasureFarm'
import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'
import { PierreFarmHoldContext, useStagedMount, __resetStagingForTests, __stagedWaitingCount, EAGER_ROWS } from '../components/pierreStaging'

describe('MeasureFarm', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

  const scroller = () => null

  /** Runs one farm cycle: tick (pick) + double rAF (measure). */
  const runCycle = () => {
    act(() => { vi.advanceTimersByTime(FARM_TICK_MS + 1) })
    act(() => { vi.advanceTimersByTime(32) }) // two rAF frames under fake timers
  }

  it('sweeps upward from the origin, measures a batch, and records real heights', () => {
    const measured = new Set<number>()
    const record = vi.fn((index: number, _key: string, px: number) => {
      expect(px).toBeGreaterThan(0)
      measured.add(index)
      return true
    })
    render(
      <MeasureFarm
        enabled
        count={6}
        originIndex={5}
        isMeasured={(i) => measured.has(i)}
        keyAt={(i) => `k${i}`}
        record={record}
        renderItem={(i) => <span>row {i}</span>}
        scrollerEl={scroller}
        measureEl={(el) => 100 + Number(el.dataset.farmIndex)}
      />,
    )
    runCycle()
    // No scroll has ever happened (deep idle from mount), so the sweep takes
    // the deep batch and covers all six rows in one pass — origin-first,
    // walking UP: above the reader is where unmeasured rows hurt.
    expect(record.mock.calls.map((c) => c[0])).toEqual([5, 4, 3, 2, 1, 0])
    expect(record.mock.calls.map((c) => c[2])).toEqual([105, 104, 103, 102, 101, 100])
    runCycle()
    // Everything measured: no re-measure churn.
    expect(record.mock.calls).toHaveLength(6)
  })

  it('does not pick a batch while paused, and never records px<=0', () => {
    const record = vi.fn(() => true)
    const { rerender } = render(
      <MeasureFarm
        enabled
        paused
        count={3}
        originIndex={2}
        isMeasured={() => false}
        keyAt={(i) => `k${i}`}
        record={record}
        renderItem={(i) => <span>{i}</span>}
        scrollerEl={scroller}
        measureEl={() => 0}
      />,
    )
    runCycle()
    expect(record).not.toHaveBeenCalled()
    // Unpause, but the measurer answers 0 (jsdom-like): still no record — a
    // zero is not a measurement, and caching it would be worse than estimating.
    rerender(
      <MeasureFarm
        enabled
        paused={false}
        count={3}
        originIndex={2}
        isMeasured={() => false}
        keyAt={(i) => `k${i}`}
        record={record}
        renderItem={(i) => <span>{i}</span>}
        scrollerEl={scroller}
        measureEl={() => 0}
      />,
    )
    runCycle()
    expect(record).not.toHaveBeenCalled()
  })

  it('records a row that draws nothing as 0 px, once', () => {
    // Its box has a width, unlike the boxes of the case above: it was laid out.
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(300)
    const heights = new Map<number, number>()
    const renderItem = vi.fn((i: number) => (i === 1 ? null : <span>row {i}</span>))
    render(
      <MeasureFarm
        enabled
        count={3}
        originIndex={2}
        isMeasured={(i) => heights.has(i)}
        keyAt={(i) => `k${i}`}
        record={(i, _key, px) => { heights.set(i, px); return true }}
        renderItem={renderItem}
        scrollerEl={scroller}
        measureEl={(el) => (el.hasChildNodes() ? 50 : 0)}
      />,
    )
    runCycle()
    expect([...heights]).toEqual([[2, 50], [1, 0], [0, 50]])
    renderItem.mockClear()
    for (let i = 0; i < 5; i++) runCycle()
    // A row that stays unmeasured is rendered again with every tick.
    expect(renderItem).not.toHaveBeenCalled()
  })

  it('holds rows appended at the tail for one idle window, and keeps sweeping above them', () => {
    // A tail append reaches `count` a commit before the window mounts the row;
    // a tick in that gap must not render a second copy of the user's just-sent
    // bubble into the transcript column.
    const measured = new Set<number>()
    const record = vi.fn((index: number) => { measured.add(index); return true })
    const renderItem = vi.fn((i: number) => <span>row {i}</span>)
    const props = {
      enabled: true,
      originIndex: 0,
      isMeasured: (i: number) => measured.has(i),
      keyAt: (i: number) => `k${i}`,
      record,
      renderItem,
      scrollerEl: scroller,
      measureEl: () => 50,
    }
    // One row, unmeasured; an idle-only farm would already sweep it. Hold it
    // out: it is the one the reader just sent and the window is about to mount.
    const { rerender } = render(<MeasureFarm {...props} count={0} />)
    rerender(<MeasureFarm {...props} count={1} />)
    runCycle()
    expect(renderItem).not.toHaveBeenCalled()
    expect(record).not.toHaveBeenCalled()
    // After the idle window the row is fair game (the reader scrolled up and
    // it never mounted: the farm's job).
    act(() => { vi.advanceTimersByTime(FARM_IDLE_MS) })
    runCycle()
    expect(record.mock.calls.map((c) => c[0])).toEqual([0])
    // A second append holds only the APPENDED index; rows above keep sweeping.
    measured.clear()
    record.mockClear()
    renderItem.mockClear()
    rerender(<MeasureFarm {...props} count={2} originIndex={1} />)
    runCycle()
    expect(record.mock.calls.map((c) => c[0])).toEqual([0])
    expect(renderItem.mock.calls.map((c) => c[0])).toEqual([0])
  })

  /** Advances the pick tick n times without the measure frames between them. */
  const runTicks = (n: number) => {
    for (let i = 0; i < n; i++) act(() => { vi.advanceTimersByTime(FARM_TICK_MS + 1) })
  }

  it('stops walking a transcript whose rows are all measured, and resumes when it grows', () => {
    // The pick had no cursor: every tick restarted at the origin and walked the
    // whole list, so a tab holding thousands of measured rows re-asked for
    // every one of them three times a second for as long as it stayed open.
    // Pinned structurally -- the question count, not the wall clock.
    const COUNT = 400
    const ORIGIN = 200
    const isMeasured = vi.fn(() => true)
    const record = vi.fn(() => true)
    const props = {
      enabled: true,
      originIndex: ORIGIN,
      isMeasured,
      keyAt: (i: number) => `k${i}`,
      record,
      renderItem: (i: number) => <span>row {i}</span>,
      scrollerEl: scroller,
      measureEl: () => 100,
    }
    const { rerender } = render(<MeasureFarm {...props} count={COUNT} />)

    runTicks(1)
    // One pass offers every row, up from the origin and then down, and finds
    // nothing to measure.
    expect(isMeasured).toHaveBeenCalledTimes(COUNT)
    expect(isMeasured.mock.calls.map((c) => c[0]).slice(0, 3)).toEqual([ORIGIN, ORIGIN - 1, ORIGIN - 2])

    isMeasured.mockClear()
    runTicks(10)
    // Both cursors are exhausted and nothing has changed: the farm asks nothing
    // at all, whatever the row count.
    expect(isMeasured).not.toHaveBeenCalled()
    expect(record).not.toHaveBeenCalled()

    // A row arrives: the sweep re-arms and walks again.
    rerender(<MeasureFarm {...props} count={COUNT + 1} />)
    runTicks(1)
    expect(isMeasured.mock.calls.length).toBeGreaterThan(0)
  })

  it('sweeps again when the height scope changes while count and width stay put', () => {
    // A switch to a cached session, or a resize that settles into a new width
    // bucket after the sweep armed on the raw width, keeps the farm enabled and
    // the row count and raw width the same while `isMeasured` now answers from
    // another height cache. The scope is what says the sweep is stale.
    const COUNT = 50
    let measuredScope = 'a'
    const isMeasured = vi.fn(() => measuredScope === 'a')
    const props = {
      enabled: true,
      count: COUNT,
      originIndex: 25,
      isMeasured,
      keyAt: (i: number) => `k${i}`,
      record: vi.fn(() => true),
      renderItem: (i: number) => <span>row {i}</span>,
      scrollerEl: scroller,
      measureEl: () => 100,
    }
    const { rerender } = render(<MeasureFarm {...props} scope="a" />)
    runTicks(2)
    isMeasured.mockClear()

    measuredScope = 'b'
    rerender(<MeasureFarm {...props} scope="b" />)
    runTicks(1)
    expect(isMeasured).toHaveBeenCalled()
  })

  it('offers a row again when the height cache refused its measurement', () => {
    // A write dropped at commit time (identity moved between pick and measure)
    // leaves the row unmeasured BEHIND the cursors, so the sweep starts over
    // rather than falling quiet on a row it never measured.
    const record = vi.fn(() => false)
    render(
      <MeasureFarm
        enabled
        count={3}
        originIndex={2}
        isMeasured={() => false}
        keyAt={(i) => `k${i}`}
        record={record}
        renderItem={(i) => <span>row {i}</span>}
        scrollerEl={scroller}
        measureEl={() => 100}
      />,
    )
    runCycle()
    expect(record.mock.calls.map((c) => c[0])).toEqual([2, 1, 0])
    runCycle()
    expect(record.mock.calls.map((c) => c[0])).toEqual([2, 1, 0, 2, 1, 0])
  })
})

describe('farmRecord identity revalidation (useVirtualChat)', () => {
  it('drops a write whose key no longer matches the item at that index', () => {
    // 60 rows: the chat window mounts the TAIL, so rows 0/1 sit outside
    // the mounted window and exercise the farm's own identity gate rather
    // than the mounted-row exclusion (pinned separately below).
    const items = Array.from({ length: 60 }, (_, i) => ({ id: `m${i}` }))
    const { result } = renderHook(() =>
      useVirtualChat({
        items,
        getKey: (it: { id: string }) => it.id,
        sessionId: `farm-test-${Math.random()}`,
      }),
    )
    expect(result.current.farmRowMounted(0)).toBe(false)
    // Stale key (indices shifted between pick and measure): dropped.
    expect(result.current.farmRecord(0, 'm1', 120)).toBe(false)
    expect(result.current.farmIsMeasured(0)).toBe(false)
    // Matching identity: recorded.
    expect(result.current.farmRecord(0, 'm0', 120)).toBe(true)
    expect(result.current.farmIsMeasured(0)).toBe(true)
    // Zero is no measurement in a list that is not laid out.
    expect(result.current.farmRecord(1, 'm1', 0)).toBe(false)
  })

  it('drops a write for a row the live window has mounted (the RO owns it)', () => {
    // The farm renders a row in its DEFAULT disclosure state, which can
    // differ from the live row's by thousands of px; two writers on one
    // cache slot oscillated (bottom rig: persistent ±2666px against a
    // parked reader). A mounted row's height comes from the RO only.
    const items = Array.from({ length: 60 }, (_, i) => ({ id: `m${i}` }))
    const { result } = renderHook(() =>
      useVirtualChat({
        items,
        getKey: (it: { id: string }) => it.id,
        sessionId: `farm-test-${Math.random()}`,
      }),
    )
    const tail = 59
    expect(result.current.farmRowMounted(tail)).toBe(true)
    expect(result.current.farmRecord(tail, 'm59', 240)).toBe(false)
    expect(result.current.farmIsMeasured(tail)).toBe(false)
  })
})

describe('PierreFarmHoldContext', () => {
  beforeEach(() => { vi.useFakeTimers(); __resetStagingForTests() })
  afterEach(() => { vi.useRealTimers() })

  it('a farm render never queues, never latches, and never reports ready', () => {
    const farmWrapper = ({ children }: { children: React.ReactNode }) => (
      <PierreFarmHoldContext.Provider value={true}>{children}</PierreFarmHoldContext.Provider>
    )
    const { result } = renderHook(() => useStagedMount(false, 'farm-key'), { wrapper: farmWrapper })
    expect(result.current).toBe(false)
    expect(__stagedWaitingCount()).toBe(0)
    // The REAL mount later must still pay the normal admission path: the farm
    // must not have latched the key. Exhaust the eager budget first so a
    // latched key would be distinguishable (latched = ready immediately).
    for (let i = 0; i < EAGER_ROWS; i++) renderHook(() => useStagedMount(false, `warm-${i}`))
    const { result: real } = renderHook(() => useStagedMount(false, 'farm-key'))
    expect(real.current).toBe(false)
    expect(__stagedWaitingCount()).toBe(1)
  })
})

describe('MeasureFarm with an incomplete input', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('does nothing instead of throwing out of its timer', () => {
    const record = vi.fn(() => true)
    // A caller that omits `isMeasured`. The prop type declares it required, so
    // production cannot reach this -- a partial test double can, and the throw
    // lands in a setInterval callback where no render catches it: every
    // assertion passes and the run still fails on an unhandled rejection.
    const partial = { isMeasured: undefined } as unknown as { isMeasured: (i: number) => boolean }
    expect(() => {
      render(
        <MeasureFarm
          enabled
          count={6}
          originIndex={5}
          isMeasured={partial.isMeasured}
          keyAt={(i) => `k${i}`}
          record={record}
          renderItem={(i) => <span>row {i}</span>}
          scrollerEl={() => null}
          measureEl={() => 100}
        />,
      )
      act(() => { vi.advanceTimersByTime(FARM_TICK_MS + 1) })
      act(() => { vi.advanceTimersByTime(32) })
    }).not.toThrow()
    // And it must not fall back to "nothing is measured" -- that would walk the
    // farm over the whole list, the most expensive response to missing input.
    expect(record).not.toHaveBeenCalled()
  })
})
