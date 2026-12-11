import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import i18next from 'i18next'
import '../i18n/all'

/**
 * The full-screen browser sheet is its own chunk. A chat card loads it only when
 * the stage opens as a sheet (a phone, or a page with no side panel), as the side
 * panel's Preview tab already loads the stage, so the dashboard's first load does
 * not carry the big view. While the chunk loads nothing shows under the card; a
 * chunk that will not load shows the stage's failure notice there with Try Again,
 * and the card's Bring back still closes the stage.
 */

const chunk = vi.hoisted(() => ({ imports: 0, fail: false }))
vi.mock('../pages/chat/BrowserLiveSheet', () => {
  chunk.imports += 1
  if (chunk.fail) throw new TypeError('Importing a module script failed.')
  return { default: ({ sessionKey }: { sessionKey: string }) => <div data-testid="browser-live-sheet" data-session={sessionKey} /> }
})

import BrowserLiveCard from '../pages/chat/BrowserLiveCard'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { browserStageStore } from '../hooks/useBrowserLive.stage'
import type { DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'

/** How many times the sheet's module was evaluated by importing the card. */
const importsWithTheCard = chunk.imports

/** The lazy import, its rejection and the boundary's commit on a loaded worker. */
const CHUNK_SETTLE_TIMEOUT_MS = 5000
const S = 'slot:abc'
const ev = { session_key: S, turn_id: 't1', state: 'live', url: 'https://example.com/', title: 'Example', browser: 'user_chrome', headless: false, steps: [] }
const frame: DecodedBrowserFrame = {
  header: { type: 'browser_frame', session_key: S, stream: '', seq: 1, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1, 2, 3]),
  receivedAt: 1,
}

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

let qc: QueryClient
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>
const wrap = (ui: ReactNode) => <QueryClientProvider client={qc}>{ui}</QueryClientProvider>

beforeEach(() => {
  browserLiveStore.__resetForTests()
  browserStageStore.__resetForTests()
  restore = browserLiveStore.__setWritesForTests({
    ack: vi.fn(async () => ({ ok: true })),
    visibility: vi.fn(async () => ({ ok: true })),
    claim: vi.fn(async () => ({ ok: true })),
    release: vi.fn(async () => ({ ok: true })),
    input: vi.fn(async () => ({ ok: true, sent: 1 })),
    open: vi.fn(async () => ({ ok: true })),
    reopen: vi.fn(async () => ({ ok: true })),
    close: vi.fn(async () => ({ ok: true })),
  })
  vi.stubGlobal('IntersectionObserver', FakeIO)
  // A phone: Expand opens the full-screen sheet rather than the side panel.
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: q.includes('max-width'), media: q, onchange: null,
    addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
  }))
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  cleanup()
  chunk.fail = false
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  browserStageStore.__resetForTests()
  qc.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('the browser sheet chunk', () => {
  it('is not loaded by importing the chat card', () => {
    expect(importsWithTheCard, `importing BrowserLiveCard evaluated BrowserLiveSheet ${importsWithTheCard} time(s); it belongs in its own chunk`).toBe(0)
  })

  it('loads when the stage opens as a sheet; a failed load stays under the card and retries', async () => {
    // React logs the render error the boundary catches; the boundary handling it is the point.
    vi.spyOn(console, 'error').mockImplementation(() => {})
    chunk.fail = true
    act(() => { browserLiveStore.applyEvent(ev); browserLiveStore.applyFrame(frame) })
    render(wrap(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />))
    expect(chunk.imports).toBe(0)
    fireEvent.pointerDown(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions')), { button: 0, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('browser-live-expand'))
    expect(browserStageStore.get(S)?.surface).toBe('sheet')
    // While the chunk loads: the folded card and nothing under it.
    expect(screen.getByTestId('browser-live-staged')).toBeInTheDocument()
    const cardSlot = screen.getByTestId('browser-live-card').parentElement!
    expect(cardSlot.children).toHaveLength(1)
    const failed = await screen.findByText(i18next.t('pages.chat.browserLiveStage.stage_load_failed'), undefined, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    expect(failed).toBeInTheDocument()
    expect(cardSlot.children).toHaveLength(2)
    // No hand-off: the composer below the card can hold an unsent draft.
    expect(screen.queryByRole('button', { name: i18next.t('components.askAgent.ask_the_agent') })).toBeNull()
    expect(screen.getByTestId('browser-live-card')).toBeInTheDocument()
    chunk.fail = false
    fireEvent.click(screen.getByRole('button', { name: i18next.t('components.errorBoundary.try_again') }))
    expect(await screen.findByTestId('browser-live-sheet', undefined, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toHaveAttribute('data-session', S)
    expect(chunk.imports).toBe(2)
    fireEvent.click(screen.getByTestId('browser-live-bring-back'))
    await waitFor(() => expect(screen.queryByTestId('browser-live-sheet')).toBeNull())
    expect(browserStageStore.get(S)).toBeNull()
  })
})
