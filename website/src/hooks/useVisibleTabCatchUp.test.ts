import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useRef } from 'react'
import { useVisibleTabCatchUp, settleCatchUp, type CatchUpLatch } from './useVisibleTabCatchUp'
import { FILE_WATCH_RETRY_ATTEMPTS, FILE_WATCH_RETRY_BASE_MS, FILE_WATCH_RETRY_MAX_MS } from './useFileWatch'

/**
 * A visible, clean tab whose `/api/file-watch` stream drops (gateway restart,
 * network drop, a 503 at connect) must follow the disk again by itself: the
 * stream reopens, and once it is open the tab re-reads its file, because
 * whatever changed while the stream was down produced no frame (#57729).
 */

class MockEventSource {
  static instances: MockEventSource[] = []
  url: string
  closed = false
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) {
    this.url = url
    MockEventSource.instances.push(this)
  }
  close() { this.closed = true }
}

const last = () => MockEventSource.instances[MockEventSource.instances.length - 1]
const openStreams = () => MockEventSource.instances.filter(es => !es.closed).length

afterEach(() => {
  MockEventSource.instances = []
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

function renderTab(initial: { active: boolean }, reconnect = true) {
  const catchUp = vi.fn()
  const onFrame = vi.fn()
  const hook = renderHook(
    ({ active }: { active: boolean }) => {
      const latch = useRef<CatchUpLatch>('due')
      // The surface settles the latch once its read is on screen.
      catchUp.mockImplementation(() => { settleCatchUp(latch) })
      useVisibleTabCatchUp({
        path: '/w/notes.md',
        active,
        watchArmable: true,
        catchUpArmable: true,
        editing: false,
        latch,
        catchUp,
        onFrame,
        reconnect,
      })
      return latch
    },
    { initialProps: initial },
  )
  return { ...hook, catchUp, onFrame }
}

describe('useVisibleTabCatchUp after a dropped stream (#57729)', () => {
  it('reopens the stream and re-reads the file once it is back, while the tab stays visible', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { catchUp, onFrame, rerender } = renderTab({ active: true })

    // The mount's catch-up read, and one stream.
    expect(catchUp).toHaveBeenCalledTimes(1)
    act(() => {
      last().onopen?.()
      last().onmessage?.({ data: JSON.stringify({ content: 'v1' }) })
    })
    expect(onFrame).toHaveBeenCalledTimes(1)

    // The stream drops. No read during the outage, however often it renders.
    act(() => { last().onerror?.() })
    for (let i = 0; i < 5; i++) rerender({ active: true })
    expect(catchUp).toHaveBeenCalledTimes(1)
    expect(openStreams()).toBe(0)

    // The reopen attempt is in flight: still no read.
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_BASE_MS) })
    expect(MockEventSource.instances).toHaveLength(2)
    expect(openStreams()).toBe(1)
    expect(catchUp).toHaveBeenCalledTimes(1)

    // It opens: the tab re-reads once, and frames flow again.
    act(() => { last().onopen?.() })
    expect(catchUp).toHaveBeenCalledTimes(2)
    act(() => { last().onmessage?.({ data: JSON.stringify({ content: 'v3' }) }) })
    expect(onFrame).toHaveBeenCalledTimes(2)
    rerender({ active: true })
    expect(catchUp).toHaveBeenCalledTimes(2)
  })

  it('reads on the reopen after several failed attempts, not once per attempt', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { catchUp } = renderTab({ active: true })
    act(() => { last().onopen?.() })
    act(() => { last().onerror?.() })
    for (let i = 0; i < 3; i++) {
      act(() => { vi.advanceTimersByTime(60_000) })
      act(() => { last().onerror?.() })
    }
    expect(catchUp).toHaveBeenCalledTimes(1)
    act(() => { vi.advanceTimersByTime(60_000) })
    act(() => { last().onopen?.() })
    expect(catchUp).toHaveBeenCalledTimes(2)
  })

  it('reads once when the reopen gives up, so a gone or unreadable file is reported', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { catchUp } = renderTab({ active: true })
    act(() => { last().onopen?.() })
    for (let i = 0; i < FILE_WATCH_RETRY_ATTEMPTS; i++) {
      act(() => { last().onerror?.() })
      act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS) })
    }
    expect(catchUp).toHaveBeenCalledTimes(1)
    act(() => { last().onerror?.() })
    expect(openStreams()).toBe(0)
    expect(catchUp).toHaveBeenCalledTimes(2)
  })

  it('without reconnect, a drop opens nothing and reads nothing while the tab stays visible', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { catchUp, rerender } = renderTab({ active: true }, false)
    act(() => { last().onopen?.() })
    act(() => { last().onerror?.() })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS * 10) })
    rerender({ active: true })
    expect(MockEventSource.instances).toHaveLength(1)
    expect(catchUp).toHaveBeenCalledTimes(1)
  })

  it('hiding and showing a tab whose stream dropped still reads on activation', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { catchUp, rerender } = renderTab({ active: true })
    act(() => { last().onopen?.() })
    act(() => { last().onerror?.() })
    rerender({ active: false })
    expect(openStreams()).toBe(0)
    rerender({ active: true })
    // The activation read does not wait for the stream to open.
    expect(catchUp).toHaveBeenCalledTimes(2)
    expect(openStreams()).toBe(1)
  })
})
