import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import '../i18n/all'

vi.mock('../pages/chat/BrowserLiveReplayStage', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../pages/chat/BrowserLiveReplayStage')>()
  return { ...actual, eventLabel: vi.fn(actual.eventLabel) }
})

import { api } from '../api/client'
import BrowserLiveStage from '../pages/chat/BrowserLiveStage'
import { eventLabel } from '../pages/chat/BrowserLiveReplayStage'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { browserStageStore } from '../hooks/useBrowserLive.stage'
import { TICK_MS } from '../pages/chat/BrowserLiveTimeline'

/**
 * What the replay player redoes on each of its 20 ticks a second.
 *
 * A tick moves the play head, so the clock, the scrubber and the picture change.
 * The step list and the timeline's markers change only when the head reaches
 * another step. `eventLabel` runs once per step row and twice per marker each
 * time those are built, so its calls count the rebuilds.
 */

const S = 'slot:abc'
const T0 = 1_700_000_000_000
/** The first step comes 2 s in, so a second of playback from the start reaches none. */
const FIRST_STEP_MS = 2000

function recording(steps: number) {
  return {
    turn_id: 't1', started_ts: T0, ended_ts: T0 + FIRST_STEP_MS + steps * 100, live: false, width: 640, height: 400,
    frames: [{ i: 0, ts: T0, w: 640, h: 400 }, { i: 1, ts: T0 + 1000, w: 640, h: 400 }],
    events: Array.from({ length: steps }, (_, k) => ({
      id: `e${k}`, ts: T0 + FIRST_STEP_MS + k * 100, op: 'click', label: `Click button ${k}`, point: { x: 10, y: 10 },
    })),
  }
}

let qc: QueryClient
let restoreWrites: ReturnType<typeof browserLiveStore.__setWritesForTests>
const wrap = (ui: ReactNode) => <QueryClientProvider client={qc}>{ui}</QueryClientProvider>
class FakeIO {
  constructor(private cb: IntersectionObserverCallback) {}
  observe(el: Element) { this.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry], this as unknown as IntersectionObserver) }
  disconnect() {}
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}

beforeEach(() => {
  browserLiveStore.__resetForTests()
  browserStageStore.__resetForTests()
  restoreWrites = browserLiveStore.__setWritesForTests({ ack: vi.fn(async () => ({})), visibility: vi.fn(async () => ({})) })
  vi.stubGlobal('IntersectionObserver', FakeIO)
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: false, media: q, onchange: null,
    addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
  }))
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  // A 600 px track, so close markers group the way they do on a real screen.
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(600)
  vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue({ turns: [] })
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  browserLiveStore.__setWritesForTests(restoreWrites)
  browserLiveStore.__resetForTests()
  browserStageStore.__resetForTests()
  qc.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe.each([20, 100, 300])('replaying a turn of %i steps', (steps) => {
  it('builds the step list and the markers again only when the head reaches a step', async () => {
    vi.spyOn(api, 'browserLiveRecording').mockResolvedValue(recording(steps))
    act(() => {
      browserLiveStore.applyEvent({ session_key: S, turn_id: 't1', state: 'live', url: 'https://example.com/', title: 'Example', browser: 'kiro_chromium', headless: true, steps: [] })
      browserLiveStore.applyEvent({ session_key: S, turn_id: 't1', state: 'done', turn_over: true, tab: 'closed' })
    })
    const stage = browserStageStore.open(S, { turnId: 't1', mode: 'replay' })
    render(wrap(<BrowserLiveStage sessionKey={S} stage={stage} active />))
    await screen.findAllByTestId('browser-replay-marker', undefined, { timeout: 5000 })
    expect(screen.getAllByTestId('browser-replay-step')).toHaveLength(steps)
    // Replay opens playing; pause it, then put the head back at 0:00.
    await waitFor(() => expect(screen.getByTestId('browser-replay-play')).toHaveAttribute('aria-pressed', 'true'))
    fireEvent.click(screen.getByTestId('browser-replay-play'))
    expect(screen.getByTestId('browser-replay-play')).toHaveAttribute('aria-pressed', 'false')
    fireEvent.keyDown(screen.getByTestId('browser-replay-play'), { key: 'Home' })
    expect(screen.getByTestId('browser-replay-clock').textContent).toContain('0:00')
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    fireEvent.click(screen.getByTestId('browser-replay-play'))
    vi.mocked(eventLabel).mockClear()
    const ticks = 1000 / TICK_MS
    // One act per tick: in a browser each tick is its own task and its own render.
    for (let k = 0; k < ticks; k++) act(() => { vi.advanceTimersByTime(TICK_MS) })
    expect(screen.getByTestId('browser-replay-clock').textContent).toContain('0:01')
    const built = vi.mocked(eventLabel).mock.calls.length
    const markers = screen.getAllByTestId('browser-replay-marker').length
    expect(built, `one second of playback (${ticks} ticks, no step reached) labelled ${built} rows and markers for ${steps} steps and ${markers} markers`).toBe(0)
    // Reaching a step still moves the highlight in the list and on the track.
    const current = () => screen.getAllByTestId('browser-replay-step').filter(s => s.getAttribute('aria-current') === 'step')
    expect(current()).toHaveLength(0)
    for (let k = 0; k < FIRST_STEP_MS / TICK_MS; k++) act(() => { vi.advanceTimersByTime(TICK_MS) })
    expect(current()).toHaveLength(1)
    expect(screen.getAllByTestId('browser-replay-marker').filter(m => m.className.includes('ring-2'))).toHaveLength(1)
  })
})
