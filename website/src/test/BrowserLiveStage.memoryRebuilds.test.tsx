import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import '../i18n/all'

import { api } from '../api/client'
import BrowserLiveStage from '../pages/chat/BrowserLiveStage'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { browserStageStore } from '../hooks/useBrowserLive.stage'
import { DEFAULT_RING_FRAMES, FrameRing, type DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'

/**
 * What the big view rebuilds from the card's memory while it shows a live turn.
 *
 * The view plays the gateway's recording when that has frames, and falls back to
 * the frames the page holds only when it has none. The fallback is built from the
 * whole frame ring (`FrameRing.all`) each time it is computed.
 */

const S = 'slot:abc'
const T0 = 1_700_000_000_000
const ev = (over: Record<string, unknown> = {}) => ({
  session_key: S, turn_id: 't1', state: 'live', url: 'https://example.com/', title: 'Example',
  browser: 'kiro_chromium', headless: true, steps: [], ...over,
})
const frame = (seq: number): DecodedBrowserFrame => ({
  header: { type: 'browser_frame', session_key: S, stream: 's1', seq, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1, 2, 3]),
  receivedAt: T0 + seq * 33,
})
const SERVER = {
  turn_id: 't1', started_ts: T0, ended_ts: null, live: true, width: 640, height: 400,
  frames: [{ i: 0, ts: T0, w: 640, h: 400 }, { i: 1, ts: T0 + 200, w: 640, h: 400 }],
  events: [{ id: 'a', ts: T0 + 100, op: 'navigate', label: '', url: 'https://example.com/' }],
}
// The marker renders once the mocked recording query resolves and the stage draws its timeline.
const RECORDING_SHOWN_TIMEOUT_MS = 5000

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
  vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue({ turns: [] })
  vi.spyOn(api, 'browserLiveRecording').mockResolvedValue(SERVER)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  cleanup()
  browserLiveStore.__setWritesForTests(restoreWrites)
  browserLiveStore.__resetForTests()
  browserStageStore.__resetForTests()
  qc.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe.each([300, 900, DEFAULT_RING_FRAMES])('the big view on a live turn whose page holds %i frames', (frames) => {
  it('builds nothing from memory while the gateway recording has frames', async () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      for (let k = 1; k <= frames; k++) browserLiveStore.applyFrame(frame(k))
    })
    const stage = browserStageStore.open(S, { turnId: null, mode: 'live' })
    render(wrap(<BrowserLiveStage sessionKey={S} stage={stage} active />))
    await screen.findAllByTestId('browser-replay-marker', undefined, { timeout: RECORDING_SHOWN_TIMEOUT_MS })
    const all = vi.spyOn(FrameRing.prototype, 'all')
    const events = 10
    for (let k = 0; k < events; k++) {
      act(() => browserLiveStore.applyEvent(ev({ step: { index: k, label: `click ${k}` } })))
    }
    const copied = all.mock.results.reduce((n, r) => n + (r.value as unknown[]).length, 0)
    expect(all.mock.calls.length, `${events} agent steps rebuilt the in-memory recording ${all.mock.calls.length} times (${copied} frames copied) while the gateway's recording was shown`).toBe(0)
  })

  it('still plays the frames it holds when the gateway keeps no recording', async () => {
    vi.mocked(api.browserLiveRecording).mockResolvedValue(null)
    act(() => {
      browserLiveStore.applyEvent(ev())
      for (let k = 1; k <= frames; k++) browserLiveStore.applyFrame(frame(k))
      browserLiveStore.applyEvent(ev({ step: { index: 0, label: 'click Sign in' } }))
    })
    const all = vi.spyOn(FrameRing.prototype, 'all')
    const stage = browserStageStore.open(S, { turnId: null, mode: 'live' })
    render(wrap(<BrowserLiveStage sessionKey={S} stage={stage} active />))
    await screen.findAllByTestId('browser-replay-marker', undefined, { timeout: RECORDING_SHOWN_TIMEOUT_MS })
    expect(all).toHaveBeenCalled()
    expect(screen.getAllByTestId('browser-replay-step').some(s => s.textContent?.includes('click Sign in'))).toBe(true)
  })
})
