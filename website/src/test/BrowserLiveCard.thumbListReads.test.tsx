import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import '../i18n/all'

import BrowserLiveCard from '../pages/chat/BrowserLiveCard'
import { api } from '../api/client'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { recordingsQueryKey, useRecordingList } from '../hooks/useBrowserLive.replay'

/**
 * How many times a chat's finished browser cards read the recordings list.
 *
 * A finished card whose frames this page no longer holds (every turn but the
 * newest two, and every turn after a reload) shows the recording's last frame,
 * which it finds in `GET /api/browser/live/{session}/recordings`. That list is
 * the same for every card of the chat and names every recorded turn, so one read
 * answers all of them.
 */

const S = 'slot:abc'
const T0 = new Date('2026-12-04T10:00:00Z').getTime()
const ev = (turn: string, over: Record<string, unknown> = {}) => ({
  session_key: S, turn_id: turn, state: 'live', url: 'https://example.com/', title: 'Example',
  browser: 'kiro_chromium', headless: true, steps: [], ...over,
})

let observed: { cb: IntersectionObserverCallback; el: Element }[] = []
class FakeIO {
  constructor(private cb: IntersectionObserverCallback) {}
  observe(el: Element) { observed.push({ cb: this.cb, el }) }
  disconnect() { observed = observed.filter(o => o.cb !== this.cb) }
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}
function intersect(visible: boolean) {
  for (const o of observed) o.cb([{ isIntersecting: visible, target: o.el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
}

let qc: QueryClient
const wrap = (ui: ReactNode) => <QueryClientProvider client={qc}>{ui}</QueryClientProvider>

beforeEach(() => {
  vi.setSystemTime(T0)
  browserLiveStore.__resetForTests()
  browserLiveStore.__setWritesForTests({ ack: vi.fn(async () => ({})), visibility: vi.fn(async () => ({})) })
  observed = []
  vi.stubGlobal('IntersectionObserver', FakeIO)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  cleanup()
  browserLiveStore.__resetForTests()
  qc.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** N browsing turns, each with its card mounted while it ran, as a chat shows them. */
function chatWithFinishedCards(n: number) {
  const turns = Array.from({ length: n }, (_, k) => ({ turn_id: `t${k + 1}`, started_ts: k + 1, frame_count: 5 }))
  const list = vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue({ turns })
  // The newest card is the running turn's; every earlier one has settled.
  const cards = (k: number, running: boolean) => wrap(
    <>
      {Array.from({ length: k }, (_, i) => (
        <BrowserLiveCard key={i} sessionKey={S} anchorKey={`call:${i + 1}`} anchorTs={null} running={running && i === k - 1} />
      ))}
    </>,
  )
  const view = render(cards(0, false))
  for (let k = 1; k <= n; k++) {
    act(() => browserLiveStore.applyEvent(ev(`t${k}`)))
    view.rerender(cards(k, true))
    act(() => browserLiveStore.applyEvent(ev(`t${k}`, { state: 'done', turn_over: true, tab: 'closed' })))
  }
  view.rerender(cards(n, false))
  return { list, view }
}

const recordedThumbs = (view: ReturnType<typeof render>) =>
  view.container.querySelectorAll('[data-testid="browser-live-done-recorded"]').length

/** Every card shows its recorded thumbnail. */
async function allThumbsShown(view: ReturnType<typeof render>, n: number) {
  await waitFor(() => expect(recordedThumbs(view)).toBe(n))
}

describe.each([5, 20, 50])('a chat with %i finished browser cards', (n) => {
  it('reads the recordings list once when the cards come on screen together', async () => {
    const { list, view } = chatWithFinishedCards(n)
    act(() => intersect(true))
    await allThumbsShown(view, n)
    const reads = list.mock.calls.length
    expect(reads, `${n} cards on screen read the ${n}-turn list ${reads} times; one read answers every card`).toBe(1)
    const srcs = [...view.container.querySelectorAll('[data-testid="browser-live-done-recorded"]')].map(img => img.getAttribute('src'))
    expect(srcs).toEqual(Array.from({ length: n }, (_, k) => `/api/browser/live/${encodeURIComponent(S)}/recordings/t${k + 1}/frames/4.jpg`))
  })

  it('does not read the list again when the cards scroll off and straight back', async () => {
    const { list, view } = chatWithFinishedCards(n)
    act(() => intersect(true))
    await allThumbsShown(view, n)
    const first = list.mock.calls.length
    act(() => intersect(false))
    expect(recordedThumbs(view)).toBe(0)
    act(() => intersect(true))
    await allThumbsShown(view, n)
    const again = list.mock.calls.length - first
    expect(again, `scrolling ${n} cards off and back read the list ${again} more times; the list read a moment ago still answers`).toBe(0)
  })

  it('reads the list once more for all of them when it is older than its 5 s stale time', async () => {
    const { list, view } = chatWithFinishedCards(n)
    act(() => intersect(true))
    await allThumbsShown(view, n)
    const first = list.mock.calls.length
    vi.setSystemTime(T0 + 6_000)
    act(() => intersect(false))
    act(() => intersect(true))
    await waitFor(() => expect(list.mock.calls.length - first).toBeGreaterThan(0))
    await allThumbsShown(view, n)
    const again = list.mock.calls.length - first
    expect(again, `${n} cards back on screen after 6 s read the list ${again} times`).toBe(1)
  })
})

it('shows a failed shared read on the card, and Retry reads the list again', async () => {
  const { list, view } = chatWithFinishedCards(1)
  list.mockRejectedValueOnce(new Error('network'))
  act(() => intersect(true))
  expect(await screen.findByTestId('browser-live-recording-failed')).toBeInTheDocument()
  fireEvent.click(screen.getByTestId('browser-live-recording-retry'))
  await allThumbsShown(view, 1)
  expect(screen.queryByTestId('browser-live-recording-failed')).toBeNull()
  expect(list).toHaveBeenCalledTimes(2)
})

function BigView() {
  useRecordingList(S, true)
  return null
}

it('reads the list again, not a failure, when the big view closes during the shared read', async () => {
  const { list, view } = chatWithFinishedCards(1)
  let answer: (v: unknown) => void = () => {}
  list.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
  act(() => intersect(true))
  expect(list).toHaveBeenCalledTimes(1)
  const big = render(wrap(<BigView />))
  big.unmount()
  await allThumbsShown(view, 1)
  expect(screen.queryByTestId('browser-live-recording-failed')).toBeNull()
  expect(list).toHaveBeenCalledTimes(2)
  answer({ turns: [] })
})

it('reads a list again once when a copy read before the cards asked still shows a turn recording', async () => {
  const { list, view } = chatWithFinishedCards(2)
  list.mockResolvedValueOnce({ turns: [
    { turn_id: 't1', started_ts: 1, frame_count: 5 },
    { turn_id: 't2', started_ts: 2, frame_count: 2, live: true },
  ] })
  const big = render(wrap(<BigView />))
  await waitFor(() => expect(qc.getQueryState(recordingsQueryKey(S))?.status).toBe('success'))
  big.unmount()
  vi.setSystemTime(T0 + 1_000)
  act(() => intersect(true))
  const t2 = `/api/browser/live/${encodeURIComponent(S)}/recordings/t2/frames/4.jpg`
  await waitFor(() => expect(view.container.querySelector(`[data-testid="browser-live-done-recorded"][src="${t2}"]`)).not.toBeNull())
  await allThumbsShown(view, 2)
  expect(list).toHaveBeenCalledTimes(2)
})

it('does not read the list again for a turn it does not name', async () => {
  const { list, view } = chatWithFinishedCards(3)
  list.mockResolvedValue({ turns: [] })
  act(() => intersect(true))
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
  vi.setSystemTime(T0 + 1_000)
  act(() => intersect(false))
  act(() => intersect(true))
  await act(async () => { await Promise.resolve() })
  expect(recordedThumbs(view)).toBe(0)
  expect(list).toHaveBeenCalledTimes(1)
})
