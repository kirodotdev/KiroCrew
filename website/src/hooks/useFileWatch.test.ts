import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useFileWatch, FILE_WATCH_RETRY_BASE_MS, FILE_WATCH_RETRY_MAX_MS, FILE_WATCH_RETRY_ATTEMPTS } from './useFileWatch'

/**
 * Regression coverage for the file-watch reconnect-loop guard.
 *
 * A directory or missing path makes the backend return 404 (api_file_watch's
 * os.path.isfile guard). EventSource auto-reconnects on error by default, so a
 * permanently-bad path (e.g. a directory opened via a clickable path chip)
 * would hammer /api/file-watch forever. useFileWatch must instead CLOSE the
 * stream on error, reopen it on a doubling backoff, and settle into a stable
 * 'error' state after a few attempts for a path whose stream never opened.
 * A stream that did open is reopened until it opens again (#57729).
 */

// Minimal controllable EventSource mock: capture instances and let tests fire
// lifecycle events synchronously.
class MockEventSource {
  static instances: MockEventSource[] = []
  url: string
  readyState = 0
  closed = false
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) {
    this.url = url
    MockEventSource.instances.push(this)
  }
  close() {
    this.closed = true
    this.readyState = 2
  }
}

afterEach(() => {
  MockEventSource.instances = []
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('useFileWatch reconnect guard', () => {
  it('closes the EventSource and reports error (no immediate reconnect) when the stream errors', () => {
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { result } = renderHook(() => useFileWatch('/some/dir', () => {}))

    // One stream opened, status connecting.
    expect(MockEventSource.instances).toHaveLength(1)
    expect(result.current.status).toBe('connecting')

    // Backend 404 (directory) → onerror fires.
    act(() => { MockEventSource.instances[0].onerror?.() })

    // The stream is closed (so the browser cannot auto-reconnect) and the hook
    // settles into a stable 'error' state — it does NOT open a second stream.
    expect(MockEventSource.instances[0].closed).toBe(true)
    expect(result.current.status).toBe('error')
    expect(MockEventSource.instances).toHaveLength(1)
  })

  it('delivers content on message and is idle with no path', () => {
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const onContent = vi.fn()
    const { result, rerender } = renderHook(
      ({ p }: { p: string | null }) => useFileWatch(p, onContent),
      { initialProps: { p: '/a/file.md' as string | null } },
    )
    act(() => {
      MockEventSource.instances[0].onopen?.()
      MockEventSource.instances[0].onmessage?.({ data: JSON.stringify({ content: 'hi' }) })
    })
    expect(result.current.status).toBe('open')
    expect(onContent).toHaveBeenCalledWith('hi', { initial: true })
    // Every later frame of the same stream follows a write.
    act(() => { MockEventSource.instances[0].onmessage?.({ data: JSON.stringify({ content: 'hi' }) }) })
    expect(onContent).toHaveBeenLastCalledWith('hi', { initial: false })

    // Clearing the path tears down and returns to idle.
    rerender({ p: null })
    expect(result.current.status).toBe('idle')
    expect(MockEventSource.instances[0].closed).toBe(true)
  })
})

describe('useFileWatch reopen after a drop (#57729)', () => {
  const last = () => MockEventSource.instances[MockEventSource.instances.length - 1]
  const useReconnectingWatch = (p: string) => useFileWatch(p, () => {}, { reconnect: true })

  it('reopens a dropped stream on the same path and delivers frames again', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const onContent = vi.fn()
    const { result } = renderHook(() => useFileWatch('/w/notes.md', onContent, { reconnect: true }))
    act(() => {
      last().onopen?.()
      last().onmessage?.({ data: JSON.stringify({ content: 'v1' }) })
    })

    // Gateway restart: the stream drops and is closed, a reopen is scheduled.
    act(() => { last().onerror?.() })
    expect(result.current.status).toBe('reconnecting')
    expect(MockEventSource.instances).toHaveLength(1)
    expect(MockEventSource.instances[0].closed).toBe(true)

    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_BASE_MS) })
    expect(MockEventSource.instances).toHaveLength(2)
    expect(result.current.status).toBe('connecting')
    expect(last().url).toBe('/api/file-watch?path=' + encodeURIComponent('/w/notes.md'))

    act(() => {
      last().onopen?.()
      last().onmessage?.({ data: JSON.stringify({ content: 'v2' }) })
    })
    expect(result.current.status).toBe('open')
    // The reopened stream's first frame is its own connect-time read.
    expect(onContent).toHaveBeenLastCalledWith('v2', { initial: true })
  })

  it('doubles the delay up to the ceiling and settles at error after the attempt cap', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { result } = renderHook(() => useReconnectingWatch('/some/dir'))
    const delays: number[] = []
    for (let i = 0; i < FILE_WATCH_RETRY_ATTEMPTS; i++) {
      const before = MockEventSource.instances.length
      act(() => { last().onerror?.() })
      let waited = 0
      while (MockEventSource.instances.length === before && waited < FILE_WATCH_RETRY_MAX_MS * 2) {
        act(() => { vi.advanceTimersByTime(1_000) })
        waited += 1_000
      }
      delays.push(waited)
    }
    expect(delays).toEqual([1_000, 2_000, 4_000, 8_000, 16_000, 30_000, 30_000, 30_000])
    expect(delays[0]).toBe(FILE_WATCH_RETRY_BASE_MS)
    expect(Math.max(...delays)).toBe(FILE_WATCH_RETRY_MAX_MS)

    // One more failure: no further stream, a stable error.
    act(() => { last().onerror?.() })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS * 10) })
    expect(MockEventSource.instances).toHaveLength(FILE_WATCH_RETRY_ATTEMPTS + 1)
    expect(result.current.status).toBe('error')
    expect(MockEventSource.instances.every(es => es.closed)).toBe(true)
  })

  it('starts the backoff over once a reopened stream opens', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    renderHook(() => useReconnectingWatch('/w/notes.md'))
    for (let round = 0; round < 3; round++) {
      for (let i = 0; i < FILE_WATCH_RETRY_ATTEMPTS - 1; i++) {
        act(() => { last().onerror?.() })
        act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS) })
      }
      act(() => { last().onopen?.() })
    }
    const before = MockEventSource.instances.length
    act(() => { last().onerror?.() })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_BASE_MS) })
    expect(MockEventSource.instances).toHaveLength(before + 1)
  })

  it('cancels a pending reopen when the path is cleared or stop() is called', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { result, rerender } = renderHook(
      ({ p }: { p: string | null }) => useFileWatch(p, () => {}, { reconnect: true }),
      { initialProps: { p: '/a.md' as string | null } },
    )
    act(() => { last().onopen?.(); last().onerror?.() })
    rerender({ p: null })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS) })
    expect(MockEventSource.instances).toHaveLength(1)
    expect(result.current.status).toBe('idle')

    rerender({ p: '/b.md' })
    expect(MockEventSource.instances).toHaveLength(2)
    act(() => { last().onopen?.(); last().onerror?.() })
    act(() => { result.current.stop() })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS) })
    expect(MockEventSource.instances).toHaveLength(2)
    expect(result.current.status).toBe('idle')
  })

  it('never reopens without the option', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource)
    const { result } = renderHook(() => useFileWatch('/w/notes.md', () => {}))
    act(() => { last().onopen?.(); last().onerror?.() })
    act(() => { vi.advanceTimersByTime(FILE_WATCH_RETRY_MAX_MS * 10) })
    expect(MockEventSource.instances).toHaveLength(1)
    expect(result.current.status).toBe('error')
  })
})
