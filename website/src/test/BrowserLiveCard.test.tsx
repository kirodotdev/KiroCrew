import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import i18next from 'i18next'
import '../i18n/all'
import { i18nT } from '../i18n/t'

import BrowserLiveCard, { browserLiveAnchor, isBrowserToolMessage } from '../pages/chat/BrowserLiveCard'
import TurnBlock from '../pages/chat/TurnBlock'
import ChatFooter from '../pages/chat/ChatFooter'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { CREWMATE_BROWSER_ROLE, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../components/chat/crewmateLiveCards'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import { api } from '../api/client'
import { browserLiveStore } from '../hooks/useBrowserLive'
import type { DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'
import { browserStageStore } from '../hooks/useBrowserLive.stage'

const openExternal = vi.fn()
vi.mock('../hooks/useFrameOpenLink', async (orig) => ({ ...(await orig<object>()), openExternal: (u: string) => openExternal(u) }))

/**
 * BrowserLiveCard, driven through the store exactly as the websocket drives it.
 *
 * The card is one element through every state; the tests assert the face each
 * state shows, the writes each control posts, the hand-back key, and that
 * TurnBlock mounts the card once per turn after the turn's last browser row
 * (and not at all for a host that cannot name the session).
 */

const S = 'slot:abc'
const ev = (over: Record<string, unknown> = {}) => ({ session_key: S, turn_id: 't1', state: 'live', url: 'https://jspaint.app/', title: 'untitled - Paint', browser: 'user_chrome', headless: false, steps: [{ label: 'open jspaint', status: 'done' }, { label: 'draw roof', status: 'active' }, { label: 'screenshot', status: 'pending' }], step: { index: 1, label: 'click · polygon tool' }, ...over })
const frame = (seq: number): DecodedBrowserFrame => ({
  header: { type: 'browser_frame', session_key: S, seq, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1, 2, 3]),
  receivedAt: seq,
})

type Writes = NonNullable<Parameters<typeof browserLiveStore.__setWritesForTests>[0]>
let writes: Required<Writes>
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>

/** The observer the card uses to report visibility; tests fire it by hand. */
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

beforeEach(() => {
  browserLiveStore.__resetForTests()
  writes = {
    ack: vi.fn(async () => ({ ok: true })),
    visibility: vi.fn(async () => ({ ok: true })),
    claim: vi.fn(async () => ({ ok: true })),
    release: vi.fn(async () => ({ ok: true })),
    input: vi.fn(async () => ({ ok: true, sent: 1 })),
    open: vi.fn(async () => ({ ok: true })),
    reopen: vi.fn(async () => ({ ok: true })),
    close: vi.fn(async () => ({ ok: true })),
  }
  restore = browserLiveStore.__setWritesForTests(writes)
  observed = []
  vi.stubGlobal('IntersectionObserver', FakeIO)
  // happy-dom has no 2D canvas; the painter is exercised by its own tests.
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})
afterEach(() => {
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const card = (running = true) => <BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running={running} />

describe('BrowserLiveCard faces', () => {
  it('renders nothing for a turn the relay has not spoken about', () => {
    const { container } = render(card())
    expect(container.querySelector('[data-testid="browser-live-card"]')).toBeNull()
  })

  it('waiting_allow: names the browser and the one step, with no switch before Allow', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'waiting_allow' })))
    render(card())
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'waiting_allow')
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.waiting_for_allow'))).toBeInTheDocument()
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.wants_browser', { browser: i18next.t('pages.chat.browserLiveCard.browser_user_chrome') }))).toBeInTheDocument()
    // No tab exists before Allow, so there is nothing to switch to yet.
    expect(screen.queryByText(/Switch to/)).toBeNull()
    expect(screen.getByText(i18nT('pages.chat.browserLiveCard.use_kiro_browser'))).toBeInTheDocument()
    expect(writes.open).not.toHaveBeenCalled()
  })

  it('live: Copy URL copies the page URL as sent (already scrubbed) and follows navigation', async () => {
    const writeText = vi.fn(async () => undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    act(() => browserLiveStore.applyEvent(ev({ url: 'https://example.com/cb?token=[REDACTED: credential]' })))
    render(card())
    fireEvent.click(screen.getByTestId('browser-live-copy-url'))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://example.com/cb?token=[REDACTED: credential]'))
    expect(await screen.findByLabelText(i18nT('components.redaction.copied'))).toBeInTheDocument()
    act(() => browserLiveStore.applyEvent(ev({ url: 'https://next.example.org/page' })))
    fireEvent.click(screen.getByTestId('browser-live-copy-url'))
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('https://next.example.org/page'))
    // Unmount before afterEach resets the store, so the reset is not an update outside act().
    cleanup()
  })

  it('live: a refused copy says it failed instead of claiming it copied', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn(async () => { throw new Error('denied') }) } })
    const realExec = Object.getOwnPropertyDescriptor(document, 'execCommand')
    Object.defineProperty(document, 'execCommand', { value: vi.fn(() => false), configurable: true })
    try {
      act(() => browserLiveStore.applyEvent(ev()))
      render(card())
      fireEvent.click(screen.getByTestId('browser-live-copy-url'))
      const notice = await screen.findByTestId('browser-live-copy-error-notice')
      expect(notice).toHaveTextContent(i18nT('pages.chat.browserLiveCard.copy_url_failed'))
      // The pill shows only the host, so the notice carries the full address to select.
      expect(screen.getByTestId('browser-live-copy-url-text')).toHaveTextContent('https://jspaint.app/')
      expect(screen.queryByLabelText(i18nT('components.redaction.copied'))).toBeNull()
      // A retry that fails again inside the 1.5s window keeps the notice up.
      fireEvent.click(screen.getByTestId('browser-live-copy-url'))
      await act(async () => { await new Promise(r => setTimeout(r, 0)) })
      expect(screen.getByTestId('browser-live-copy-error-notice')).toBeInTheDocument()
      // Dismissed, then retried inside the same window: the notice comes back.
      fireEvent.click(within(screen.getByTestId('browser-live-copy-error')).getByRole('button', { name: /dismiss/i }))
      expect(screen.queryByTestId('browser-live-copy-error-notice')).toBeNull()
      fireEvent.click(screen.getByTestId('browser-live-copy-url'))
      await act(async () => { await new Promise(r => setTimeout(r, 0)) })
      expect(screen.getByTestId('browser-live-copy-error-notice')).toBeInTheDocument()
      // The notice outlives the 1.5s acknowledgement; the page moving on clears it.
      act(() => browserLiveStore.applyEvent(ev({ url: 'https://next.example.org/page' })))
      expect(screen.queryByTestId('browser-live-copy-error-notice')).toBeNull()
      // Unmount before afterEach resets the store, so the reset is not an update outside act().
      cleanup()
    } finally {
      if (realExec) Object.defineProperty(document, 'execCommand', realExec)
      else delete (document as unknown as Record<string, unknown>).execCommand
    }
  })

  it('live: Copied resets when the page changes', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn(async () => undefined) } })
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    fireEvent.click(screen.getByTestId('browser-live-copy-url'))
    expect(await screen.findByLabelText(i18nT('components.redaction.copied'))).toBeInTheDocument()
    act(() => browserLiveStore.applyEvent(ev({ url: 'https://next.example.org/page' })))
    expect(screen.getByLabelText(i18nT('components.redaction.link_copy_url'))).toBeInTheDocument()
    cleanup()
  })

  it('live: no Copy URL before the page has a URL', () => {
    act(() => browserLiveStore.applyEvent(ev({ url: '' })))
    render(card())
    expect(screen.queryByTestId('browser-live-copy-url')).toBeNull()
    // Unmount before afterEach resets the store, so the reset is not an update outside act().
    cleanup()
  })

  it('live: address, browser chip, current action, Take over, no step list', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    // The header row holds Take over and one overflow menu trigger: two controls.
    // Copy URL is the address pill's own affordance, inside the pill.
    const header = screen.getByTestId('browser-live-live').querySelector('.border-b')!
    const copy = screen.getByTestId('browser-live-copy-url')
    expect([...header.querySelectorAll('button')].filter(b => b !== copy)).toHaveLength(2)
    expect(copy.closest('.rounded-md')).toContainElement(screen.getByText('jspaint.app'))
    expect(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions'))).toBeInTheDocument()
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'live')
    expect(screen.getByText('jspaint.app')).toBeInTheDocument()
    expect(screen.getByText('· untitled - Paint')).toBeInTheDocument()
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.browser_user_chrome'))).toBeInTheDocument()
    expect(screen.getByText('click · polygon tool')).toBeInTheDocument()
    // The card shows only the current action; the side panel lists the steps.
    expect(screen.queryByRole('list', { name: i18next.t('pages.chat.browserLiveCard.steps') })).toBeNull()
    expect(screen.queryByText('open jspaint')).toBeNull()
    expect(screen.queryByText('draw roof')).toBeNull()
    // No frame yet: the placeholder, not a canvas.
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.waiting_for_first_frame'))).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-canvas')).toBeNull()
  })

  it('the first frame swaps the placeholder for the canvas sized to the frame', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    act(() => browserLiveStore.applyFrame(frame(1)))
    const canvas = screen.getByTestId('browser-live-canvas') as HTMLCanvasElement
    expect(canvas).toBeInTheDocument()
    expect(canvas.getAttribute('data-interactive')).toBeNull()
    expect(writes.ack).toHaveBeenCalledWith(S, 1, '')  // the test frame names no stream
  })

  it('Take over claims; the card grows, says who is in control, and Esc hands back', async () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    act(() => browserLiveStore.applyFrame(frame(1)))
    fireEvent.click(screen.getByTestId('browser-live-take-over'))
    expect(writes.claim).toHaveBeenCalledWith(S)
    const root = screen.getByTestId('browser-live-card')
    expect(root).toHaveAttribute('data-state', 'in_control')
    expect(root).toHaveAttribute('data-grown', 'true')
    const label = screen.getByText(i18next.t('pages.chat.browserLiveCard.you_are_in_control'))
    expect(label).toBeInTheDocument()
    // Narrow-first: the takeover header wraps, and below `sm` only its icons show.
    expect(label.parentElement).toHaveClass('flex-wrap')
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.kiro_paused'))).toHaveClass('hidden', 'sm:inline')
    // The action bubble leaves while the person drives, and no list shows.
    expect(screen.queryByRole('list')).toBeNull()
    const canvas = screen.getByTestId('browser-live-canvas')
    expect(canvas).toHaveAttribute('data-interactive', 'true')
    // Typing goes to the browser, not to the transcript.
    fireEvent.keyDown(canvas, { key: 'a', code: 'KeyA' })
    // Keystrokes go out one at a time on a promise chain, so the send lands a
    // microtask later.
    await waitFor(() => expect(writes.input).toHaveBeenCalledWith(S, expect.objectContaining({ type: 'key', action: 'down', key: 'a', text: 'a' })))
    fireEvent.keyDown(canvas, { key: 'Escape', code: 'Escape' })
    // The held "a" is released on the canvas's chain first, then the hand-back goes.
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'live')
    await waitFor(() => expect(writes.release).toHaveBeenCalledWith(S))
    expect(writes.input).toHaveBeenCalledTimes(2)
    expect(writes.input).toHaveBeenLastCalledWith(S, expect.objectContaining({ type: 'key', action: 'up', key: 'a' }))
    expect(writes.input.mock.invocationCallOrder[1]).toBeLessThan(writes.release.mock.invocationCallOrder[0])
  })

  it('the Hand back button releases too', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(card())
    fireEvent.click(screen.getByText(i18next.t('pages.chat.browserLiveCard.hand_back')))
    expect(writes.release).toHaveBeenCalledWith(S)
  })

  it('login_needed: the live card with a sign-in banner whose button claims', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'login_needed' })))
    render(card())
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.take_over_to_sign_in'))).toBeInTheDocument()
    const buttons = screen.getAllByText(i18next.t('pages.chat.browserLiveCard.take_over'))
    fireEvent.click(buttons[buttons.length - 1])
    expect(writes.claim).toHaveBeenCalledWith(S)
  })

  it('login_needed: the sign-in banner\'s Take over has a resting fill and a strong edge on its tint', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'login_needed' })))
    render(card())
    const banner = screen.getByText(i18next.t('pages.chat.browserLiveCard.take_over_to_sign_in')).closest('[role="status"]') as HTMLElement
    const takeOver = within(banner).getByRole('button', { name: i18next.t('pages.chat.browserLiveCard.take_over') })
    expect(takeOver).toHaveClass('bg-bg-elevated', 'border-border-strong')
    expect(takeOver).not.toHaveClass('bg-transparent')
    expect(takeOver).not.toHaveClass('border-border')
  })

  it('done: one line with the host, the step count, the browser, Replay and Last frame', () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      browserLiveStore.applyFrame(frame(1))
      browserLiveStore.applyFrame(frame(2))
      browserLiveStore.applyEvent(ev({ state: 'done' }))
    })
    render(card(false))
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'done')
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.browsed_host', { host: 'jspaint.app' }))).toBeInTheDocument()
    const summary = screen.getByText(/tab kept open/)
    expect(summary).toHaveTextContent(i18next.t('pages.chat.browserLiveCard.steps_count', { count: 3 }))
    expect(summary).toHaveTextContent(i18next.t('pages.chat.browserLiveCard.browser_user_chrome'))
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.replay_steps', { count: 3 }))).toBeInTheDocument()
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.open_in', { browser: 'Chrome' }))).toBeInTheDocument()
    // Two actions in the row, never three (max-two-buttons-per-row).
    expect(screen.getByTestId('browser-live-done-actions').querySelectorAll('button').length).toBe(2)
    // No takeover affordance on a finished turn.
    expect(screen.queryByTestId('browser-live-take-over')).toBeNull()
  })

  it('done on a headless Kiro browser offers no window to open', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', browser: 'kiro_chromium', headless: true })))
    render(card(false))
    expect(screen.queryByText(/Open in/)).toBeNull()
    expect(screen.getByText(/headless/)).toBeInTheDocument()
  })

  it('error: the done line carries the server detail through ErrorNotice', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'error', detail: 'Chrome closed the port' })))
    render(card(false))
    expect(screen.getByText('Chrome closed the port')).toBeInTheDocument()
  })

  it('reports visibility from the observer and clears it on unmount', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    const { unmount } = render(card())
    expect(observed).toHaveLength(1)
    act(() => intersect(true))
    expect(writes.visibility.mock.calls).toEqual([[S, true]])
    act(() => intersect(false))
    expect(writes.visibility.mock.calls).toEqual([[S, true], [S, false]])
    act(() => intersect(true))
    unmount()
    expect(writes.visibility.mock.calls.at(-1)).toEqual([S, false])
  })

  it('sends a visibility change again after the gateway did not take it', async () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    writes.visibility.mockRejectedValueOnce(new Error('offline'))
    act(() => intersect(true))
    await waitFor(() => expect(writes.visibility).toHaveBeenCalledTimes(1))
    // The card leaves and returns on screen; the lost "visible" must go out again.
    act(() => intersect(false))
    act(() => intersect(true))
    expect(writes.visibility.mock.calls).toEqual([[S, true], [S, false], [S, true]])
  })

  it('does not repeat a visibility the gateway already took', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(card())
    act(() => intersect(true))
    act(() => intersect(true))
    expect(writes.visibility.mock.calls).toEqual([[S, true]])
  })

  it('sanitises the page title and the step labels', () => {
    act(() => browserLiveStore.applyEvent(ev({ title: '<img src=x onerror=alert(1)>Paint', step: { index: 0, label: 'click <b>here</b>' } })))
    render(card())
    expect(document.querySelector('img[onerror]')).toBeNull()
    expect(document.querySelector('b')).toBeNull()
  })
})

describe('the in-control header and where the dashboard is read', () => {
  const openIn = () => i18next.t('pages.chat.browserLiveCard.open_in', { browser: 'Chrome' })
  const expand = () => i18next.t('pages.chat.browserLiveCard.expand')
  let originalLocation: Location

  beforeEach(() => {
    browserStageStore.__resetForTests()
    originalLocation = window.location
  })
  afterEach(async () => {
    // Unmount inside act: the Radix menu and the stage sheet settle their exit a tick later.
    await act(async () => { cleanup(); await Promise.resolve() })
    Object.defineProperty(window, 'location', { value: originalLocation, writable: true, configurable: true })
    browserStageStore.__resetForTests()
  })

  function dashboardOn(hostname: string) {
    // happy-dom's location getters do not survive a spread, so each field is named.
    Object.defineProperty(window, 'location', {
      value: { protocol: 'http:', hostname, host: `${hostname}:6776`, origin: `http://${hostname}:6776`, pathname: '/chat', search: '', hash: '', href: `http://${hostname}:6776/chat` },
      writable: true,
      configurable: true,
    })
  }
  // The menu is a Radix popper that positions itself a tick after opening.
  const openMenu = () => act(async () => {
    fireEvent.pointerDown(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions')), { button: 0, pointerType: 'mouse' })
    await Promise.resolve()
  })
  // A store write (open, release, claim) settles a microtask later; let it land inside the test.
  const settle = () => act(async () => { await Promise.resolve() })

  it('on a phone (not the gateway host): the menu offers Expand and no Open in Chrome', async () => {
    dashboardOn('crew.tailnet.example')
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(card())
    expect(screen.getByTestId('browser-live-live').querySelector('.border-b')!.querySelectorAll('button')).toHaveLength(2)
    await openMenu()
    // Open in Chrome raises a window on the gateway host, which this device cannot see.
    expect(screen.queryByText(openIn())).toBeNull()
    expect(screen.getByText(expand())).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('browser-live-expand'))
    expect(browserStageStore.get(S)).toMatchObject({ turnId: null, mode: 'live' })
    await settle()
  })

  it('on the gateway host: the menu offers Expand and Open in Chrome', async () => {
    dashboardOn('127.0.0.1')
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(card())
    expect(screen.getByTestId('browser-live-live').querySelector('.border-b')!.querySelectorAll('button')).toHaveLength(2)
    await openMenu()
    expect(screen.getByTestId('browser-live-expand')).toBeInTheDocument()
    fireEvent.click(screen.getByText(openIn()))
    expect(writes.open).toHaveBeenCalledWith(S)
    await settle()
  })

  it('the hand-back bar keeps its edits in the store, drops them on a new takeover, and never restores a choice no longer offered', async () => {
    dashboardOn('crew.tailnet.example')
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    const first = render(card())
    fireEvent.change(screen.getByTestId('browser-live-handback-note'), { target: { value: 'half ' } })
    fireEvent.click(screen.getAllByTestId('browser-live-handback-choice')[0])
    expect(browserLiveStore.handBackDraft(S, 't1')).toEqual({ choice: i18next.t('pages.chat.browserLiveHandback.choice_done'), note: 'half ' })
    // The next bar of this turn (Expand, Bring back) shows the same edits, note as typed.
    first.unmount()
    const second = render(card())
    expect(screen.getByTestId('browser-live-handback-note')).toHaveValue('half ')
    expect(screen.getAllByTestId('browser-live-handback-choice')[0]).toHaveAttribute('aria-pressed', 'true')
    // The agent now offers other choices: the kept one is not among them, so it is not pressed and not sent.
    second.unmount()
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control', handback_options: ['Signed in', 'Code needed'] })))
    const third = render(card())
    expect(screen.queryAllByTestId('browser-live-handback-choice').filter(b => b.getAttribute('aria-pressed') === 'true')).toHaveLength(0)
    expect(screen.getByTestId('browser-live-handback-note')).toHaveValue('half ')
    fireEvent.keyDown(screen.getByTestId('browser-live-handback-note'), { key: 'Enter' })
    await waitFor(() => expect(writes.release).toHaveBeenCalledWith(S, { note: 'half' }))
    await waitFor(() => expect(browserLiveStore.handBackDraft(S, 't1')).toBeUndefined())
    // Leaving control by any route (here the gateway's own events, as when the person
    // hands back and takes over again from a phone) ends the edits: a later takeover
    // in the same turn starts empty, whatever an earlier bar held.
    third.unmount()
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(card())
    fireEvent.change(screen.getByTestId('browser-live-handback-note'), { target: { value: 'left over' } })
    act(() => browserLiveStore.applyEvent(ev({ state: 'live' })))
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    expect(screen.getByTestId('browser-live-handback-note')).toHaveValue('')
    await settle()
  })

  it('the live menu and the done row hide Open in Chrome off the gateway host too', async () => {
    dashboardOn('crew.tailnet.example')
    act(() => browserLiveStore.applyEvent(ev()))
    const live = render(card())
    await openMenu()
    expect(screen.getByTestId('browser-live-expand')).toBeInTheDocument()
    expect(screen.queryByText(openIn())).toBeNull()
    live.unmount()
    act(() => browserLiveStore.applyEvent(ev({ state: 'done' })))
    render(card(false))
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.browsed_host', { host: 'jspaint.app' }))).toBeInTheDocument()
    expect(screen.queryByText(openIn())).toBeNull()
    await settle()
  })
})

describe('copy and open the page URL in the reader\'s own browser', () => {
  const openNewTab = () => i18next.t('pages.chat.browserLiveCard.open_in_new_tab')
  const unavailable = () => i18next.t('pages.chat.browserLiveCard.open_in_new_tab_unavailable')

  // The menu row stays, reads as inert with its reason, and keeps the menu open.
  function expectMenuOpenUnavailable() {
    const item = screen.getByTestId('browser-live-open-url-menu')
    expect(item).toHaveAttribute('aria-disabled', 'true')
    expect(item).toHaveAttribute('title', unavailable())
    expect(item).toHaveTextContent(unavailable())
    fireEvent.click(item)
    expect(openExternal).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-expand')).toBeInTheDocument()
  }
  // The done row icon stays, names the action, describes the reason, opens nothing.
  function expectDoneOpenUnavailable() {
    const open = screen.getByTestId('browser-live-open-url')
    expect(open).toHaveAttribute('aria-disabled', 'true')
    expect(open).toHaveAccessibleName(openNewTab())
    expect(open).toHaveAccessibleDescription(unavailable())
    fireEvent.click(open)
    expect(openExternal).not.toHaveBeenCalled()
  }
  let originalLocation: Location

  beforeEach(() => {
    openExternal.mockClear()
    originalLocation = window.location
  })
  afterEach(async () => {
    // Unmount inside act: the Radix menu settles its exit a tick later.
    await act(async () => { cleanup(); await Promise.resolve() })
    Object.defineProperty(window, 'location', { value: originalLocation, writable: true, configurable: true })
  })

  function dashboardOn(hostname: string) {
    Object.defineProperty(window, 'location', {
      value: { protocol: 'http:', hostname, host: `${hostname}:6776`, origin: `http://${hostname}:6776`, pathname: '/chat', search: '', hash: '', href: `http://${hostname}:6776/chat` },
      writable: true,
      configurable: true,
    })
  }
  const openMenu = () => act(async () => {
    fireEvent.pointerDown(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions')), { button: 0, pointerType: 'mouse' })
    await Promise.resolve()
  })

  it('done: Copy URL beside the host copies the URL as sent and acknowledges it', async () => {
    const writeText = vi.fn(async () => undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url: 'https://example.com/cb?token=[REDACTED: credential]' })))
    render(card(false))
    const copy = screen.getByTestId('browser-live-copy-url')
    expect(copy.parentElement).toHaveTextContent(i18next.t('pages.chat.browserLiveCard.browsed_host', { host: 'example.com' }))
    fireEvent.click(copy)
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://example.com/cb?token=[REDACTED: credential]'))
    expect(await screen.findByLabelText(i18nT('components.redaction.copied'))).toBeInTheDocument()
    // The host line's icons are not row actions ("Two actions, never three").
    const actions = screen.getByTestId('browser-live-done-actions')
    expect(within(actions).queryByTestId('browser-live-copy-url')).toBeNull()
    expect(within(actions).queryByTestId('browser-live-open-url')).toBeNull()
  })

  it('done: a refused copy shows the same notice as the live view, with the full address', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn(async () => { throw new Error('denied') }) } })
    const realExec = Object.getOwnPropertyDescriptor(document, 'execCommand')
    Object.defineProperty(document, 'execCommand', { value: vi.fn(() => false), configurable: true })
    try {
      act(() => browserLiveStore.applyEvent(ev({ state: 'done' })))
      render(card(false))
      fireEvent.click(screen.getByTestId('browser-live-copy-url'))
      const notice = await screen.findByTestId('browser-live-copy-error-notice')
      expect(notice).toHaveTextContent(i18nT('pages.chat.browserLiveCard.copy_url_failed'))
      expect(screen.getByTestId('browser-live-copy-url-text')).toHaveTextContent('https://jspaint.app/')
      fireEvent.click(within(screen.getByTestId('browser-live-copy-error')).getByRole('button', { name: /dismiss/i }))
      expect(screen.queryByTestId('browser-live-copy-error-notice')).toBeNull()
    } finally {
      if (realExec) Object.defineProperty(document, 'execCommand', realExec)
      else delete (document as unknown as Record<string, unknown>).execCommand
    }
  })

  it('live menu and done row: Open in new tab opens the page URL in the reader\'s browser', async () => {
    act(() => browserLiveStore.applyEvent(ev({ url: 'https://example.com/requests/42' })))
    const live = render(card())
    await openMenu()
    fireEvent.click(screen.getByTestId('browser-live-open-url-menu'))
    expect(openExternal).toHaveBeenCalledWith('https://example.com/requests/42')
    await act(async () => { live.unmount(); await Promise.resolve() })
    openExternal.mockClear()
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url: 'https://example.com/requests/42' })))
    render(card(false))
    const open = screen.getByTestId('browser-live-open-url')
    expect(open).toHaveAccessibleName(openNewTab())
    fireEvent.click(open)
    expect(openExternal).toHaveBeenCalledWith('https://example.com/requests/42')
    expect(writes.open).not.toHaveBeenCalled()
  })

  it('done: unavailable Open in new tab reveals its reason to keyboard and touch users without opening the page', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url: 'chrome://newtab/' })))
    render(card(false))
    const open = screen.getByTestId('browser-live-open-url')

    act(() => { open.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent(unavailable())
    fireEvent.blur(open)
    expect(screen.queryByRole('tooltip')).toBeNull()

    fireEvent.pointerEnter(open, { pointerType: 'touch' })
    fireEvent.pointerDown(open, { pointerType: 'touch' })
    fireEvent.pointerUp(open, { pointerType: 'touch' })
    fireEvent.mouseEnter(open)
    fireEvent.mouseDown(open)
    fireEvent.focus(open)
    expect(screen.getByRole('tooltip')).toHaveTextContent(unavailable())
    fireEvent.mouseUp(open)
    fireEvent.click(open)
    expect(openExternal).not.toHaveBeenCalled()

    fireEvent.scroll(window)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.pointerDown(open, { pointerType: 'touch' })
    fireEvent.pointerUp(open, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toHaveTextContent(unavailable())
    fireEvent.click(open)
    expect(openExternal).not.toHaveBeenCalled()
  })

  it.each([
    ['a non-http(s) page', 'chrome://newtab/'],
    ['a URL carrying a redaction marker', 'https://example.com/cb?token=[REDACTED: credential]'],
  ])('shows Open in new tab disabled with its reason for %s, and keeps Copy URL', async (_what, url) => {
    act(() => browserLiveStore.applyEvent(ev({ url })))
    const live = render(card())
    expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
    await openMenu()
    expectMenuOpenUnavailable()
    await act(async () => { live.unmount(); await Promise.resolve() })
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url })))
    render(card(false))
    expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
    expectDoneOpenUnavailable()
  })

  it('shows Open in new tab disabled with its reason at the live URL bound on both faces, and keeps Copy URL', async () => {
    const prefix = 'https://example.com/'
    const url = prefix + 'a'.repeat(4096 - prefix.length)
    expect(url).toHaveLength(4096)

    act(() => browserLiveStore.applyEvent(ev({ url })))
    const live = render(card())
    expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
    await openMenu()
    expectMenuOpenUnavailable()
    await act(async () => { live.unmount(); await Promise.resolve() })

    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url })))
    render(card(false))
    expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
    expectDoneOpenUnavailable()
  })

  it('offers Open in new tab for a headless browser on a dashboard read off the gateway host', async () => {
    dashboardOn('crew.tailnet.example')
    act(() => browserLiveStore.applyEvent(ev({ browser: 'kiro_chromium', headless: true })))
    const live = render(card())
    await openMenu()
    expect(screen.getByTestId('browser-live-open-url-menu')).toBeInTheDocument()
    expect(screen.queryByText(/Open in (Chrome|Edge)/)).toBeNull()
    await act(async () => { live.unmount(); await Promise.resolve() })
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', browser: 'kiro_chromium', headless: true })))
    render(card(false))
    fireEvent.click(screen.getByTestId('browser-live-open-url'))
    expect(openExternal).toHaveBeenCalledWith('https://jspaint.app/')
  })

  it.each([
    ['127.0.0.1', 'http://127.0.0.1:5173/'],
    ['[::1]', 'http://[::1]:5173/'],
    ['localhost', 'http://localhost:5173/'],
    ['ip6-localhost', 'http://ip6-localhost:5173/'],
    ['ip6-loopback', 'http://ip6-loopback:5173/'],
  ])('never opens a gateway-loopback page (%s), even on a loopback dashboard: shows it disabled and keeps Copy URL', async (_host, url) => {
    for (const dashboard of ['crew.tailnet.example', '127.0.0.1']) {
      dashboardOn(dashboard)
      act(() => browserLiveStore.applyEvent(ev({ state: 'done', url })))
      const view = render(card(false))
      expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
      expectDoneOpenUnavailable()
      await act(async () => { view.unmount(); await Promise.resolve() })
    }
  })

  it('hides Open in new tab on both faces when the turn has no page address', async () => {
    act(() => browserLiveStore.applyEvent(ev({ url: undefined })))
    const live = render(card())
    await openMenu()
    expect(screen.getByTestId('browser-live-expand')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-open-url-menu')).toBeNull()
    await act(async () => { live.unmount(); await Promise.resolve() })
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', url: undefined })))
    render(card(false))
    expect(screen.queryByTestId('browser-live-open-url')).toBeNull()
  })
})

describe('anchors and the tool-row test', () => {
  it('recognises the browser tool by its trusted name first, then by its pill text', () => {
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 browser', cls: '', meta: { tool_name: 'browser' } })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 browser', cls: '' })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 @browser', cls: '' })).toBe(true)
    // The real wire form: the gateway's managed-MCP tool arrives as @server/tool
    // (regression: the card never mounted for a live turn because this read false).
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 @kirocrew-core/browser', cls: '', meta: { mcp_server: 'kirocrew-core' } })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 @kirocrew-core/browser', cls: '', meta: { tool_name: 'kirocrew-core___browser' } })).toBe(true)
    // opencode has no _meta identity and fuses the title; Crew's own server is accepted.
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core_browser', cls: '' })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core___browser', cls: '' })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core_browser_history', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core_open_browser', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 other-server_browser', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 @kirocrew-core/browser_history', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 @kirocrew-core/open_browser', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 browser_harness_x', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 browser', cls: '', meta: { tool_name: 'shell' } })).toBe(false)
    expect(isBrowserToolMessage({ role: 'assistant', content: '🔧 browser', cls: '' })).toBe(false)
  })

  it('finds the browser row in the mcp__server__tool form an ACP backend names it with', () => {
    // A Claude Code (ACP) row: no stamped tool_name, and the pill reads the
    // backend's own MCP spelling.
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 mcp__kirocrew-core__browser', cls: '', meta: { tool_call_id: 'toolu_1' } })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 x', cls: '', meta: { tool_name: 'mcp__kirocrew-core__browser' } })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 mcp__kirocrew-core__browser_history', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 mcp__kirocrew-core__open_browser', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 x', cls: '', meta: { tool_name: 'mcp__kirocrew-core__open_browser' } })).toBe(false)
  })

  it('finds the browser row in the "server: tool" title claude-agent-acp writes', () => {
    // The row a claude-backed chat stored, read from a live gateway with
    // claude-agent-acp 0.113.0: no stamped tool_name, title `<server>: <tool>`.
    expect(isBrowserToolMessage({ role: 'tool', content: 'Tool: kirocrew-core: browser', cls: '', meta: { tool_call_id: 'toolu_1' } })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core: browser', cls: '' })).toBe(true)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core: browser_history', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 kirocrew-core: open_browser', cls: '' })).toBe(false)
    expect(isBrowserToolMessage({ role: 'tool', content: '🔧 other-server: browser', cls: '' })).toBe(false)
  })

  it('anchors on the call id, else the timestamp, and reads seconds as ms', () => {
    expect(browserLiveAnchor({ role: 'tool', content: '', cls: '', ts: '1761000000.5', meta: { tool_call_id: 'tc1' } })).toEqual({ key: 'call:tc1', ts: 1761000000500 })
    expect(browserLiveAnchor({ role: 'tool', content: '', cls: '', ts: '2026-10-22T10:00:00Z' })).toEqual({ key: 'ts:2026-10-22T10:00:00Z', ts: Date.parse('2026-10-22T10:00:00Z') })
    expect(browserLiveAnchor({ role: 'tool', content: '', cls: '' })).toEqual({ key: 'ts:', ts: null })
  })
})

describe('TurnBlock mounts the card', () => {
  const row = (id: string, tool: string): TurnItem => ({ kind: 'single', msg: { role: 'tool', content: `🔧 ${tool}`, cls: '', ts: String(Math.floor(Date.now() / 1000) + Number(id)), meta: { tool_call_id: `tc-${id}`, tool_name: tool } }, idx: Number(id) }) // flake-ok: the settled-turn binding compares the row clock with the record's client clock (±120 s)
  const text: TurnItem = { kind: 'single', msg: { role: 'assistant', content: 'The house is drawn and the screenshot sits in the card above, in red and blue.', cls: '', ts: '1761000099' }, idx: 99 }
  const turn = (items: TurnItem[], complete = false): Extract<DisplayItem, { kind: 'turn' }> => ({ kind: 'turn', items, complete })
  const renderItem = (it: TurnItem) => <div data-testid={`row-${it.kind === 'single' ? (it.msg.meta?.tool_call_id as string) ?? it.msg.role : 'group'}`} />

  it('once per turn, after the last browser row, when the host names the session', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    const { container } = render(<TurnBlock turn={turn([row('1', 'read'), row('2', 'browser'), row('3', 'browser'), row('4', 'shell')])} renderItem={renderItem} browserLiveSessionKey={S} />)
    const cards = screen.getAllByTestId('browser-live-card')
    expect(cards).toHaveLength(1)
    const order = Array.from(container.querySelectorAll('[data-testid^="row-"], [data-testid="browser-live-card"]')).map(e => e.getAttribute('data-testid'))
    expect(order).toEqual(['row-tc-1', 'row-tc-2', 'row-tc-3', 'browser-live-card', 'row-tc-4'])
  })

  it('mounts on an opencode fused row, which carries no trusted name', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    const fused: TurnItem = { kind: 'single', msg: { role: 'tool', content: '🔧 kirocrew-core_browser', cls: '', ts: String(Math.floor(Date.now() / 1000)), meta: { tool_call_id: 'tc-fused' } }, idx: 0 } // flake-ok: the settled-turn binding compares the row clock with the record's client clock (±120 s)
    render(<TurnBlock turn={turn([fused])} renderItem={renderItem} browserLiveSessionKey={S} />)
    expect(screen.getAllByTestId('browser-live-card')).toHaveLength(1)
  })

  it('not at all without a session key, nor for a turn with no browser call', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(<TurnBlock turn={turn([row('2', 'browser')])} renderItem={renderItem} />)
    expect(screen.queryByTestId('browser-live-card')).toBeNull()
    render(<TurnBlock turn={turn([row('1', 'read')])} renderItem={renderItem} browserLiveSessionKey={S} />)
    expect(screen.queryByTestId('browser-live-card')).toBeNull()
  })

  it('a settled turn keeps its card as the done line, outside the fold', () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      browserLiveStore.applyEvent(ev({ state: 'done' }))
    })
    render(<TurnBlock turn={turn([row('2', 'browser'), text], true)} renderItem={renderItem} browserLiveSessionKey={S} collapseAll />)
    const c = screen.getByTestId('browser-live-card')
    expect(c).toHaveAttribute('data-state', 'done')
    expect(c.closest('[data-collapsed="true"]')).toBeNull()
  })
})

describe('a crewmate chat (tool rows filtered) mounts the card', () => {
  const tool = (id: string, name: string) => ({ role: 'tool', content: `🔧 ${name}`, cls: '', ts: String(Math.floor(Date.now() / 1000)), meta: { tool_call_id: id, tool_name: name } }) // flake-ok: the settled-turn binding compares the row clock with the record's client clock (±120 s)
  const user = { role: 'user', content: 'Draw a house', cls: '' }

  it('keeps one card row per turn and drops every other tool row', () => {
    const rows = filterCrewmateChatWithLiveCards([user, tool('a', 'read'), tool('b', 'browser'), tool('c', 'browser'), user, tool('d', 'browser')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, 'user', CREWMATE_BROWSER_ROLE])
    expect(rows[1].meta?.tool_call_id).toBe('b')
  })

  it('a steer joins the running turn, so it keeps that turn\'s one card', () => {
    const steer = { role: 'user', content: 'also the door', cls: '', meta: { steer: true } }
    const rows = filterCrewmateChatWithLiveCards([user, tool('b', 'browser'), steer, tool('c', 'browser')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, 'user'])
    const wake = { role: 'nudge', content: '[auto-nudge cycle 2]', cls: '', meta: { steer: true } }
    expect(filterCrewmateChatWithLiveCards([user, tool('b', 'browser'), wake, tool('c', 'browser')]).map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE])
  })

  it('a parked send drawn in place keeps the running turn\'s one card too', () => {
    const parked = { role: 'user', content: 'and a tree', cls: '', meta: { queuedBubble: true } }
    const rows = filterCrewmateChatWithLiveCards([user, tool('b', 'browser'), parked, tool('c', 'browser')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, 'user'])
    expect(rows[1].meta?.cardTurnOver).toBeUndefined()
  })

  it('a send parked at send time keeps the card until the running turn ends', () => {
    const echo = { role: 'user', content: 'and a tree', cls: '', meta: { queuedEntryId: 'q1' } }
    const end = { role: 'assistant', content: 'Done.', cls: '', meta: { turn_stats: { tools: 2 } } }
    const rows = filterCrewmateChatWithLiveCards([user, tool('b', 'browser'), echo, tool('c', 'browser'), end, tool('d', 'browser')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, 'user', 'assistant', CREWMATE_BROWSER_ROLE])
    expect(rows[1].meta?.tool_call_id).toBe('b')
    expect(rows[1].meta?.cardTurnOver).toBe(true)
    expect(rows[4].meta?.cardTurnOver).toBeUndefined()
  })

  it('a later turn, a hidden patrol wake included, marks the card\'s turn over', () => {
    const wake = { role: 'nudge', content: '[auto-nudge cycle 2]', cls: '' }
    const rows = filterCrewmateChatWithLiveCards([user, tool('b', 'browser'), wake, tool('d', 'browser')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, CREWMATE_BROWSER_ROLE])
    expect(rows[1].meta?.cardTurnOver).toBe(true)
    expect(rows[2].meta?.cardTurnOver).toBeUndefined()
  })

  it('draws the card through the shared list', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(<ChatMessageList messages={filterCrewmateChatWithLiveCards([user, tool('b', 'browser')])} running renderers={crewmateLiveCardRenderers(S)} />)
    expect(screen.getAllByTestId('browser-live-card')).toHaveLength(1)
  })
})

describe('ChatFooter while the person holds the browser', () => {
  it('reads "waiting for you to hand the browser back" instead of Thinking', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(<ChatFooter running stopping={false} state="running" lastRole="tool" browserSessionKey={S} />)
    expect(screen.getByRole('status')).toHaveAccessibleName(i18next.t('pages.chat.browserLiveCard.waiting_for_hand_back'))
    act(() => browserLiveStore.applyEvent(ev({ state: 'live' })))
    expect(screen.getByRole('status')).toHaveAccessibleName(i18next.t('pages.chat.chatFooter.thinking'))
  })
})

describe('the finished card reopens live', () => {
  it('done -> Open live (button or thumbnail) -> the same card is live and takes over', async () => {
    act(() => {
      browserLiveStore.applyEvent(ev({ browser: 'kiro_chromium', headless: true }))
      browserLiveStore.applyFrame(frame(1))
      browserLiveStore.applyEvent(ev({ state: 'done', browser: 'kiro_chromium', headless: true, turn_over: true, tab: 'open' }))
    })
    render(card(false))
    const open = screen.getByTestId('browser-live-open-live')
    expect(open).toHaveTextContent(i18next.t('pages.chat.browserLiveCard.open_live'))
    expect(screen.getByTestId('browser-live-done-actions').querySelectorAll('button').length).toBe(2)
    fireEvent.click(open)
    expect(writes.reopen).toHaveBeenCalledWith(S, 't1')
    fireEvent.click(screen.getByTestId('browser-live-done-thumb'))
    expect(writes.reopen).toHaveBeenCalledTimes(2)
    // The server's event turns the same card live.
    act(() => browserLiveStore.applyEvent(ev({ state: 'live', browser: 'kiro_chromium', headless: true, turn_over: true, tab: 'open' })))
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'live')
    fireEvent.click(screen.getByTestId('browser-live-take-over'))
    expect(writes.claim).toHaveBeenCalledWith(S)
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'in_control')
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })

  it('user Chrome: Open live replaces Open in Chrome in the done row (two actions)', () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      browserLiveStore.applyFrame(frame(1))
      browserLiveStore.applyEvent(ev({ state: 'done', turn_over: true, tab: 'open' }))
    })
    render(card(false))
    const row = screen.getByTestId('browser-live-done-actions')
    expect(row.querySelectorAll('button').length).toBe(2)
    expect(screen.getByTestId('browser-live-open-live')).toBeInTheDocument()
    expect(screen.queryByText(i18next.t('pages.chat.browserLiveCard.open_in', { browser: 'Chrome' }))).toBeNull()
  })

  it('the reopened view offers Close (and only a reopened one does)', async () => {
    act(() => browserLiveStore.applyEvent(ev({ turn_over: false })))
    const { unmount } = render(card(true))
    fireEvent.pointerDown(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions')), { button: 0, pointerType: 'mouse' })
    expect(screen.queryByTestId('browser-live-close-live')).toBeNull()
    unmount()
    act(() => browserLiveStore.applyEvent(ev({ state: 'live', turn_over: true, tab: 'open' })))
    render(card(true))
    fireEvent.pointerDown(screen.getByLabelText(i18next.t('pages.chat.browserLiveCard.more_actions')), { button: 0, pointerType: 'mouse' })
    const close = await screen.findByTestId('browser-live-close-live')
    fireEvent.click(close)
    expect(writes.close).toHaveBeenCalledWith(S)
  })

  it('a closed tab says so and keeps Replay, with no Open live', () => {
    act(() => {
      browserLiveStore.applyEvent(ev({ browser: 'kiro_chromium', headless: true }))
      browserLiveStore.applyFrame(frame(1))
      browserLiveStore.applyEvent(ev({ state: 'done', browser: 'kiro_chromium', headless: true, turn_over: true, tab: 'closed' }))
    })
    render(card(false))
    expect(screen.queryByTestId('browser-live-open-live')).toBeNull()
    expect(screen.getByText(new RegExp(i18next.t('pages.chat.browserLiveCard.tab_closed')))).toBeInTheDocument()
    expect(screen.getByText(i18next.t('pages.chat.browserLiveCard.replay_steps', { count: 3 }))).toBeInTheDocument()
  })

  it('an older card does not offer Open live once a newer turn owns the session', () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      browserLiveStore.applyEvent(ev({ state: 'done', turn_over: true, tab: 'open' }))
    })
    render(card(false))
    expect(screen.getByTestId('browser-live-open-live')).toBeInTheDocument()
    act(() => browserLiveStore.applyEvent(ev({ turn_id: 't2', state: 'live', turn_over: false })))
    expect(screen.queryByTestId('browser-live-open-live')).toBeNull()
  })
})

describe('the done card thumbnail without a frame in memory', () => {
  // A card rebuilt from the server's done event (another window, a reconnect)
  // holds no frame: the recording's last frame stands in for the globe.
  const done = () => act(() => browserLiveStore.applyEvent(ev({ state: 'done', browser: 'kiro_chromium', headless: true, turn_over: true, tab: 'closed' })))

  it('shows the recording\'s last frame and keeps Replay', async () => {
    const list = vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue({ turns: [{ turn_id: 't1', started_ts: 1, frame_count: 5 }] })
    done()
    render(card(false))
    act(() => intersect(true))
    const img = await screen.findByTestId('browser-live-done-recorded')
    expect(img.getAttribute('src')).toBe(`/api/browser/live/${encodeURIComponent(S)}/recordings/t1/frames/4.jpg`)
    expect(list).toHaveBeenCalledWith(S, expect.anything())
    expect(screen.getByTestId('browser-live-replay')).toBeInTheDocument()
  })

  it('says so when the recording cannot be loaded, and Retry reads it again', async () => {
    const list = vi.spyOn(api, 'browserLiveRecordings')
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValue({ turns: [{ turn_id: 't1', started_ts: 1, frame_count: 5 }] })
    done()
    render(card(false))
    act(() => intersect(true))
    expect(await screen.findByTestId('browser-live-recording-failed')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-replay')).toBeNull()
    fireEvent.click(screen.getByTestId('browser-live-recording-retry'))
    expect(await screen.findByTestId('browser-live-done-recorded')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-live-recording-failed')).toBeNull()
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('shows no error when the gateway simply keeps no recordings', async () => {
    vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue(null)
    done()
    render(card(false))
    act(() => intersect(true))
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.queryByTestId('browser-live-recording-failed')).toBeNull()
  })

  it('keeps the globe when the gateway recorded no frame of the turn', async () => {
    vi.spyOn(api, 'browserLiveRecordings').mockResolvedValue({ turns: [{ turn_id: 't1', started_ts: 1, frame_count: 0 }] })
    done()
    render(card(false))
    act(() => intersect(true))
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.queryByTestId('browser-live-done-recorded')).toBeNull()
    expect(screen.queryByTestId('browser-live-replay')).toBeNull()
  })
})

describe('a frame that lands after a quick turn ended', () => {
  it('is kept as the thumbnail when the turn had none, and only then', () => {
    act(() => {
      browserLiveStore.applyEvent(ev())
      browserLiveStore.applyEvent(ev({ state: 'done', turn_over: true }))
      browserLiveStore.applyFrame(frame(1)) // was in flight as the turn ended
    })
    const turn = browserLiveStore.sessionTurns(S).find(t => t.turnId === 't1')!
    expect(turn.hasFrame).toBe(true)
    expect(turn.ring.length).toBe(1)
    act(() => browserLiveStore.applyFrame(frame(2)))
    expect(browserLiveStore.sessionTurns(S).find(t => t.turnId === 't1')!.ring.length).toBe(1)
  })
})

describe('BrowserLiveCard under a policy that turns browsing off', () => {
  const governed = async (browseEnabled: boolean) => {
    const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ browse_enabled: browseEnabled } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}>{card()}</QueryClientProvider>)
    return qc
  }

  it('is one line with no takeover, live or replay control', async () => {
    act(() => browserLiveStore.applyEvent(ev()))
    await governed(false)
    const line = await screen.findByTestId('browser-live-policy-off')
    expect(line).toHaveTextContent(i18next.t('pages.settings.browserPanel.policy_off'))
    expect(screen.queryByTestId('browser-live-card')).toBeNull()
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('watches its own visibility again once the policy is lifted', async () => {
    act(() => browserLiveStore.applyEvent(ev()))
    const qc = await governed(false)
    await screen.findByTestId('browser-live-policy-off')
    act(() => qc.setQueryData(['dashboardConfig'], { browse_enabled: true }))
    const root = await screen.findByTestId('browser-live-card')
    expect(observed.map(o => o.el)).toContain(root)
  })

  it('is the live card as before when the policy permits', async () => {
    act(() => browserLiveStore.applyEvent(ev()))
    await governed(true)
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
    expect(screen.getByTestId('browser-live-card')).toHaveAttribute('data-state', 'live')
    expect(screen.queryByTestId('browser-live-policy-off')).toBeNull()
  })
})

// A read-only transcript (a Bot's Working transcript) draws the card view-only:
// the picture and the reading controls, no control over the browser.
describe('BrowserLiveCard view-only', () => {
  const viewOnly = () => <BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running viewOnly />

  it('live: no Take over, the picture takes no input or press, and Copy link still works', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(viewOnly())
    act(() => browserLiveStore.applyFrame(frame(1)))
    expect(screen.queryByTestId('browser-live-take-over')).toBeNull()
    const canvas = screen.getByTestId('browser-live-canvas')
    expect(canvas.getAttribute('data-interactive')).toBeNull()
    fireEvent.pointerDown(canvas)
    fireEvent.click(canvas)
    fireEvent.wheel(canvas, { deltaY: 40 })
    fireEvent.keyDown(canvas, { key: 'a', code: 'KeyA' })
    expect(writes.claim).not.toHaveBeenCalled()
    expect(writes.input).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-copy-url')).toBeInTheDocument()
    // Unmounted before afterEach resets the store (an update outside act otherwise).
    cleanup()
  })

  it('in control (taken elsewhere): no Hand back and no note bar; the live view hands back', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    render(viewOnly())
    act(() => browserLiveStore.applyFrame(frame(1)))
    expect(screen.getByTestId('browser-live-canvas').getAttribute('data-interactive')).toBeNull()
    expect(screen.queryByTestId('browser-live-handback')).toBeNull()
    expect(screen.queryByText(i18next.t('pages.chat.browserLiveCard.hand_back'))).toBeNull()
    expect(writes.release).not.toHaveBeenCalled()
    cleanup()
  })

  it('a takeover made elsewhere leaves the reader\'s focus where it was', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    render(<><button data-testid="reader-control">Copy</button>{viewOnly()}</>)
    act(() => browserLiveStore.applyFrame(frame(1)))
    const mine = screen.getByTestId('reader-control')
    mine.focus()
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    expect(document.activeElement).toBe(mine)
    cleanup()
  })

  it('waiting_allow and login_needed offer no way to act on the browser', () => {
    act(() => browserLiveStore.applyEvent(ev({ state: 'waiting_allow' })))
    const view = render(viewOnly())
    expect(screen.queryByText(i18nT('pages.chat.browserLiveCard.use_kiro_browser'))).toBeNull()
    view.unmount()
    act(() => browserLiveStore.applyEvent(ev({ state: 'login_needed' })))
    render(viewOnly())
    expect(screen.queryByText(i18next.t('pages.chat.browserLiveCard.take_over'))).toBeNull()
    // No instruction it cannot follow here: the sign-in line asks for a Take over.
    expect(screen.queryByText(i18next.t('pages.chat.browserLiveCard.take_over_to_sign_in'))).toBeNull()
    cleanup()
  })

  it('done: no Replay, Open live or Open in: each reaches the live browser', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    act(() => browserLiveStore.applyFrame(frame(1)))
    act(() => browserLiveStore.applyEvent(ev({ state: 'done', tab: 'open' })))
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running={false} viewOnly />)
    expect(screen.queryByTestId('browser-live-open-live')).toBeNull()
    expect(screen.queryByTestId('browser-live-replay')).toBeNull()
    expect(screen.queryByTestId('browser-live-done-thumb')).toBeNull()
    // Nor Open in: bringing the Bot's real tab forward is not reading.
    expect(screen.queryByText(/^Open in /)).toBeNull()
    cleanup()
  })
})
