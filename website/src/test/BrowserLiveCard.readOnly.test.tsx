import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import '../i18n/all'
import { i18nT } from '../i18n/t'

import BrowserLiveCard from '../pages/chat/BrowserLiveCard'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { browserStageStore } from '../hooks/useBrowserLive.stage'
import type { DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'

/**
 * A read-only app's chat (`permissions.browserReadOnly`): the gateway refuses take
 * over, input, open-in-browser and Open live for it, so the card offers none of
 * them, and says the browser is read only where Take over would be. A chat whose
 * event carries no `read_only` keeps every control.
 */

const S = 'app-shop-1'
const ev = (over: Record<string, unknown> = {}) => ({ session_key: S, turn_id: 't1', state: 'live', url: 'https://shop.example/p/1', title: 'Boots', browser: 'user_chrome', headless: false, steps: [{ label: 'open', status: 'active' }], step: { index: 0, label: 'open' }, ...over })
const frame = (): DecodedBrowserFrame => ({
  header: { type: 'browser_frame', session_key: S, seq: 1, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1, 2, 3]),
  receivedAt: 1,
})

type Writes = NonNullable<Parameters<typeof browserLiveStore.__setWritesForTests>[0]>
let writes: Required<Pick<Writes, 'ack' | 'visibility' | 'claim' | 'open' | 'reopen'>>
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>

class FakeIO {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}

beforeEach(() => {
  browserLiveStore.__resetForTests()
  writes = {
    ack: vi.fn(async () => ({ ok: true })),
    visibility: vi.fn(async () => ({ ok: true })),
    claim: vi.fn(async () => ({ ok: true })),
    open: vi.fn(async () => ({ ok: true })),
    reopen: vi.fn(async () => ({ ok: true })),
  }
  restore = browserLiveStore.__setWritesForTests(writes)
  vi.stubGlobal('IntersectionObserver', FakeIO)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})
afterEach(() => {
  cleanup()
  browserStageStore.close(S)
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const card = (running = true) => <BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running={running} />
const openInLabel = () => i18nT('pages.chat.browserLiveCard.open_in', { browser: i18nT('pages.chat.browserLiveCard.chrome') })

describe('BrowserLiveCard on a read-only app\'s chat', () => {
  it('live: no Take over, a read-only line instead, and a click on the frame claims nothing', () => {
    act(() => { browserLiveStore.applyEvent(ev({ read_only: true })); browserLiveStore.applyFrame(frame()) })
    render(card())
    expect(screen.queryByTestId('browser-live-take-over')).toBeNull()
    expect(screen.getByTestId('browser-live-read-only')).toHaveTextContent(i18nT('pages.chat.browserLiveCard.read_only'))
    expect(screen.queryByText(i18nT('pages.chat.browserLiveCard.click_to_take_over'))).toBeNull()
    fireEvent.click(screen.getByTestId('browser-live-canvas'))
    expect(writes.claim).not.toHaveBeenCalled()
  })

  it('the big view shows Read only where Take over was', async () => {
    act(() => { browserLiveStore.applyEvent(ev({ read_only: true })); browserLiveStore.applyFrame(frame()) })
    render(card())
    act(() => { browserStageStore.open(S, { turnId: null, mode: 'live', preferSheet: true }) })
    // The sheet is its own chunk: wait for its picture, then read its header.
    await screen.findByTestId('browser-live-stage-picture', {}, { timeout: 5000 })
    expect(screen.queryByTestId('browser-live-stage-take-over')).toBeNull()
    expect(screen.getAllByTestId('browser-live-read-only').length).toBeGreaterThan(0)
  })

  it('login_needed: no sign-in Take over', () => {
    act(() => { browserLiveStore.applyEvent(ev({ state: 'login_needed', read_only: true })) })
    render(card())
    expect(screen.queryByText(i18nT('pages.chat.browserLiveCard.take_over_to_sign_in'))).toBeNull()
    expect(screen.queryByRole('button', { name: i18nT('pages.chat.browserLiveCard.take_over') })).toBeNull()
  })

  it('done with its tab open: no Open live and no Open in the browser window', () => {
    act(() => { browserLiveStore.applyEvent(ev({ state: 'done', tab: 'open', read_only: true })) })
    render(card(false))
    expect(screen.getByTestId('browser-live-done')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-open-live')).toBeNull()
    expect(screen.queryByText(new RegExp(i18nT('pages.chat.browserLiveCard.tab_kept_open')))).toBeNull()
    expect(screen.queryByText(openInLabel())).toBeNull()
    expect(writes.open).not.toHaveBeenCalled()
    expect(writes.reopen).not.toHaveBeenCalled()
  })

  it('a chat whose event carries no read_only keeps Take over, Open live and Open in', () => {
    act(() => { browserLiveStore.applyEvent(ev()) })
    const { unmount } = render(card())
    expect(screen.getByTestId('browser-live-take-over')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-read-only')).toBeNull()
    unmount()
    act(() => { browserLiveStore.applyEvent(ev({ state: 'done', tab: 'open' })) })
    render(card(false))
    expect(screen.getByTestId('browser-live-open-live')).toBeInTheDocument()
  })
})
