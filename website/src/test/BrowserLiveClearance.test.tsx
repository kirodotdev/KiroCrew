import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import '../i18n/all'

import BrowserLiveCard from '../pages/chat/BrowserLiveCard'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { ASIDE_ATTR, CLEARANCE_GAP_PX, TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS, growingTopOverlays, holdPinnedPromptAside, overlayInset, overlayOverlap, overlayScope, pinnedPromptAside } from '../pages/chat/browserLiveClearance'
import type { DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'

/**
 * Taking over grows the card; its header (who is in control, Hand back) must
 * not end up under the transcript's top overlay (the title row and the pinned
 * prompt banner the transcript scrolls under).
 */

const S = 'slot:abc'
const ev = (over: Record<string, unknown> = {}) => ({
  session_key: S, turn_id: 't1', state: 'live', url: 'https://github.com/login', title: 'Sign in',
  browser: 'kiro_chromium', headless: true, steps: [], ...over,
})
const frame = (seq: number): DecodedBrowserFrame => ({
  header: { type: 'browser_frame', session_key: S, stream: '', seq, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1, 2, 3]),
  receivedAt: seq,
})
const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 800, width: 800, height: bottom - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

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

type Writes = NonNullable<Parameters<typeof browserLiveStore.__setWritesForTests>[0]>
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>

beforeEach(() => {
  browserLiveStore.__resetForTests()
  const ok = vi.fn(async () => ({ ok: true }))
  const writes: Required<Writes> = { ack: ok, visibility: ok, claim: ok, release: ok, input: ok, open: ok, reopen: ok, close: ok }
  restore = browserLiveStore.__setWritesForTests(writes)
  vi.stubGlobal('IntersectionObserver', FakeIO)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})
afterEach(() => {
  // Unmount before the store reset: its notify() would otherwise re-render the
  // still-mounted card outside act() (this hook runs before RTL's own cleanup).
  cleanup()
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

/** A scrolling transcript with the overlay over its top, and the card inside it. */
function mountUnderOverlay(cardTop: number, overlayBottom: number) {
  const overlay = document.createElement('div')
  overlay.setAttribute(TOP_OVERLAY_ATTR, '')
  document.body.appendChild(overlay)
  const scroller = document.createElement('div')
  scroller.style.overflowY = 'auto'
  Object.defineProperty(scroller, 'scrollHeight', { value: 5000 })
  Object.defineProperty(scroller, 'clientHeight', { value: 800 })
  scroller.scrollTop = 1000
  document.body.appendChild(scroller)
  vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(0, overlayBottom))
  const view = render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />, { container: scroller })
  const card = screen.getByTestId('browser-live-card')
  // The card's top moves with the scroller, as layout would move it.
  const start = scroller.scrollTop
  vi.spyOn(card, 'getBoundingClientRect').mockImplementation(() => rect(cardTop + (start - scroller.scrollTop), cardTop + 600))
  return { overlay, scroller, card, view }
}

describe('the grown card keeps its header clear of the top overlay', () => {
  it('measures how far the card sits under the overlay, and nothing when it is clear', () => {
    const card = document.createElement('div')
    const overlay = document.createElement('div')
    overlay.setAttribute('data-testid', 'pinned-prompt')
    document.body.append(card, overlay)
    vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(40, 150))
    vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(100, 700))
    expect(overlayOverlap(card)).toBe(150 + CLEARANCE_GAP_PX - 100)
    vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(200, 800))
    expect(overlayOverlap(card)).toBe(0)
    overlay.remove()
    card.remove()
  })

  it('the room a grown card may fill leaves out what the overlay covers', () => {
    const scroller = document.createElement('div')
    const overlay = document.createElement('div')
    overlay.setAttribute(TOP_OVERLAY_ATTR, '')
    document.body.append(scroller, overlay)
    vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(40, 840))
    vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(0, 150))
    // 150 - 40 covered, plus the gap: the card's height cap shrinks by this much.
    expect(overlayInset(scroller)).toBe(110 + CLEARANCE_GAP_PX)
    overlay.remove()
    expect(overlayInset(scroller)).toBe(0)
    scroller.remove()
  })

  it('taking over scrolls the card down from under the pinned prompt, so its header shows', async () => {
    vi.useFakeTimers()
    act(() => { browserLiveStore.applyEvent(ev()); browserLiveStore.applyFrame(frame(1)) })
    const { scroller, card } = mountUnderOverlay(100, 150)
    expect(overlayOverlap(card)).toBe(58)
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    await act(async () => { vi.advanceTimersByTime(500) })
    expect(scroller.scrollTop).toBe(1000 - 58)
    expect(overlayOverlap(card)).toBe(0)
    expect(screen.getByText('You are in control')).toBeInTheDocument()
  })

  it('a growing overlay (the top-down dock) that grows after the settle pass is cleared again', async () => {
    vi.useFakeTimers()
    let roCallback: ResizeObserverCallback | null = null
    const observed: Element[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb: ResizeObserverCallback) { roCallback = cb }
      observe(el: Element) { observed.push(el) }
      unobserve() {}
      disconnect() { roCallback = null }
    })
    act(() => { browserLiveStore.applyEvent(ev()); browserLiveStore.applyFrame(frame(1)) })
    const { overlay, scroller, card } = mountUnderOverlay(100, 150)
    overlay.setAttribute(TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS)
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    await act(async () => { vi.advanceTimersByTime(500) })
    expect(scroller.scrollTop).toBe(1000 - 58)
    expect(observed).toContain(overlay)
    // The dock grows 100 px after the settle pass: the card is cleared again.
    vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(0, 250))
    expect(overlayOverlap(card)).toBe(100)
    act(() => { roCallback?.([], {} as ResizeObserver) })
    expect(scroller.scrollTop).toBe(1000 - 158)
    expect(overlayOverlap(card)).toBe(0)
    overlay.remove()
  })

  it('only an overlay marked as growing is re-cleared on resize (the title row is not)', () => {
    const title = document.createElement('div')
    title.setAttribute(TOP_OVERLAY_ATTR, '')
    const dock = document.createElement('div')
    dock.setAttribute(TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS)
    document.body.append(title, dock)
    expect(growingTopOverlays()).toContain(dock)
    expect(growingTopOverlays()).not.toContain(title)
    title.remove()
    dock.remove()
    expect(growingTopOverlays()).not.toContain(dock)
  })

  it('the grown frame re-fits under a pinned prompt that appears as the transcript scrolls', async () => {
    act(() => { browserLiveStore.applyEvent(ev({ state: 'in_control' })); browserLiveStore.applyFrame(frame(1)) })
    const scroller = document.createElement('div')
    scroller.style.overflowY = 'auto'
    Object.defineProperty(scroller, 'clientHeight', { value: 800 })
    vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(0, 800))
    document.body.appendChild(scroller)
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />, { container: scroller })
    const box = screen.getByTestId('browser-live-frame-box')
    // No banner yet: the whole visible height minus the margin.
    await waitFor(() => expect(box.style.maxHeight).toBe('784px'))
    const banner = document.createElement('div')
    banner.setAttribute('data-testid', 'pinned-prompt')
    vi.spyOn(banner, 'getBoundingClientRect').mockReturnValue(rect(90, 150))
    document.body.appendChild(banner)
    scroller.dispatchEvent(new Event('scroll'))
    // The banner covers 150 px of the top (plus the gap): the frame gives that up,
    // so with the transcript held at its bottom the card's header sits below it.
    await waitFor(() => expect(box.style.maxHeight).toBe(`${800 - (150 + CLEARANCE_GAP_PX) - 16}px`))
    // A host that keeps more room than that with its scroller's top padding wins.
    scroller.style.paddingTop = '200px'
    scroller.dispatchEvent(new Event('scroll'))
    await waitFor(() => expect(box.style.maxHeight).toBe(`${800 - 200 - 16}px`))
    banner.remove()
    scroller.remove()
  })

  it('the pinned-prompt banner steps aside while the person holds the browser, and comes back', async () => {
    act(() => { browserLiveStore.applyEvent(ev()); browserLiveStore.applyFrame(frame(1)) })
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />)
    expect(pinnedPromptAside()).toBe(false)
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    expect(pinnedPromptAside()).toBe(true)
    // index.css hides the banner's whole band while <html> carries the attribute.
    expect(document.documentElement).toHaveAttribute(ASIDE_ATTR)
    const css = readFileSync(resolve(__dirname, '../index.css'), 'utf8')
    expect(css).toMatch(/html\[data-browser-live-takeover\] \[data-pinned-prompt-band\] \{\s*visibility: hidden !important;/)
    act(() => browserLiveStore.applyEvent(ev({ state: 'live' })))
    expect(pinnedPromptAside()).toBe(false)
  })

  it('a card in a split view is measured against its own pane\'s overlay, never another pane\'s', () => {
    const pane = (promptBottom: number) => {
      const root = document.createElement('div')
      root.setAttribute('data-chat-pane', '')
      const prompt = document.createElement('div')
      prompt.setAttribute('data-testid', 'pinned-prompt')
      const card = document.createElement('div')
      root.append(prompt, card)
      document.body.appendChild(root)
      vi.spyOn(prompt, 'getBoundingClientRect').mockReturnValue(rect(promptBottom - 40, promptBottom))
      vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(promptBottom - 10, promptBottom + 300))
      return { root, card }
    }
    const upper = pane(60)
    const lower = pane(460)
    expect(overlayOverlap(upper.card)).toBe(10 + CLEARANCE_GAP_PX)
    expect(overlayOverlap(lower.card)).toBe(10 + CLEARANCE_GAP_PX)
    upper.root.remove()
    lower.root.remove()
  })

  it('a banner set aside (visibility hidden) covers nothing', () => {
    const card = document.createElement('div')
    const overlay = document.createElement('div')
    overlay.setAttribute('data-testid', 'pinned-prompt')
    overlay.style.visibility = 'hidden'
    document.body.append(card, overlay)
    vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(40, 150))
    vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(100, 700))
    expect(overlayOverlap(card)).toBe(0)
    card.remove()
    overlay.remove()
  })

  it('two cards in control hold the banner aside until both hand back', () => {
    const a = holdPinnedPromptAside()
    const b = holdPinnedPromptAside()
    a()
    a()
    expect(pinnedPromptAside()).toBe(true)
    b()
    expect(pinnedPromptAside()).toBe(false)
  })

  it('a card already clear of the overlay is left where it is', async () => {
    vi.useFakeTimers()
    act(() => { browserLiveStore.applyEvent(ev()); browserLiveStore.applyFrame(frame(1)) })
    const { scroller } = mountUnderOverlay(300, 150)
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    await act(async () => { vi.advanceTimersByTime(500) })
    expect(scroller.scrollTop).toBe(1000)
  })
})

/** One split-view pane at `top`, 400 px tall: a scrolling transcript and a
 *  top-down composer dock over its top 120 px, marked as a growing overlay. */
function paneAt(top: number) {
  const root = document.createElement('div')
  root.setAttribute('data-chat-pane', '')
  const scroller = document.createElement('div')
  scroller.style.overflowY = 'auto'
  Object.defineProperty(scroller, 'scrollHeight', { value: 5000 })
  Object.defineProperty(scroller, 'clientHeight', { value: 400 })
  scroller.scrollTop = 1000
  const dock = document.createElement('div')
  dock.setAttribute(TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS)
  root.append(scroller, dock)
  document.body.appendChild(root)
  vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(top, top + 400))
  vi.spyOn(dock, 'getBoundingClientRect').mockReturnValue(rect(top, top + 120))
  onTestFinished(() => root.remove())
  return { root, scroller, dock }
}

/** Two panes stacked by split-down, top-down on in both: the lower pane's dock
 *  (bottom edge 520) is lower on screen than the upper pane's (120). */
function stackedPanes() {
  return { upper: paneAt(0), lower: paneAt(400) }
}

/** A ResizeObserver stub that records every element any observer watches. */
function recordObserved(): Element[] {
  const observed: Element[] = []
  vi.stubGlobal('ResizeObserver', class {
    observe(el: Element) { observed.push(el) }
    unobserve() {}
    disconnect() {}
  })
  return observed
}

describe('a card in a split-view pane clears only its own pane overlays', () => {
  it('overlap and inset count the card pane dock, never the pane stacked below', () => {
    const { upper, lower } = stackedPanes()
    const card = document.createElement('div')
    upper.scroller.appendChild(card)
    vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(100, 700))
    expect(overlayScope(card)).toBe(upper.root)
    expect(overlayOverlap(card)).toBe(120 + CLEARANCE_GAP_PX - 100)
    expect(overlayInset(upper.scroller)).toBe(120 + CLEARANCE_GAP_PX)
    // The lower pane's own card still clears the lower pane's dock.
    expect(overlayInset(lower.scroller)).toBe(120 + CLEARANCE_GAP_PX)
  })

  it('on the single-chat page, with no pane, the page overlays still count', () => {
    const title = document.createElement('div')
    title.setAttribute(TOP_OVERLAY_ATTR, '')
    const dock = document.createElement('div')
    dock.setAttribute(TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS)
    const scroller = document.createElement('div')
    const card = document.createElement('div')
    scroller.appendChild(card)
    document.body.append(title, dock, scroller)
    onTestFinished(() => { title.remove(); dock.remove(); scroller.remove() })
    vi.spyOn(title, 'getBoundingClientRect').mockReturnValue(rect(0, 48))
    vi.spyOn(dock, 'getBoundingClientRect').mockReturnValue(rect(48, 200))
    vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(0, 800))
    vi.spyOn(card, 'getBoundingClientRect').mockReturnValue(rect(100, 700))
    expect(overlayScope(card)).toBe(document)
    expect(overlayOverlap(card)).toBe(200 + CLEARANCE_GAP_PX - 100)
    expect(overlayInset(scroller)).toBe(200 + CLEARANCE_GAP_PX)
    expect(growingTopOverlays(overlayScope(card))).toEqual([dock])
  })

  it('taking over in the upper pane scrolls past its own dock only and watches only that dock', async () => {
    vi.useFakeTimers()
    const observed = recordObserved()
    const { upper, lower } = stackedPanes()
    act(() => { browserLiveStore.applyEvent(ev()); browserLiveStore.applyFrame(frame(1)) })
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />, { container: upper.scroller })
    const card = screen.getByTestId('browser-live-card')
    vi.spyOn(card, 'getBoundingClientRect').mockImplementation(() => rect(100 + (1000 - upper.scroller.scrollTop), 700))
    act(() => browserLiveStore.applyEvent(ev({ state: 'in_control' })))
    await act(async () => { vi.advanceTimersByTime(500) })
    // 120 + gap - 100: the lower pane's dock (bottom 520) would scroll 428.
    expect(upper.scroller.scrollTop).toBe(1000 - 28)
    expect(observed).toContain(upper.dock)
    // Neither the clearance nor the frame fit watches the other pane's dock.
    expect(observed).not.toContain(lower.dock)
  })

  it('the frame in the upper pane fits under its own dock, not the lower pane dock', async () => {
    recordObserved()
    const { upper } = stackedPanes()
    act(() => { browserLiveStore.applyEvent(ev({ state: 'in_control' })); browserLiveStore.applyFrame(frame(1)) })
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />, { container: upper.scroller })
    const box = screen.getByTestId('browser-live-frame-box')
    // 400 visible, less the 128 its dock covers and the 16 margin. Counting the
    // lower pane's dock (528 covered) leaves nothing to measure, and the frame
    // falls back to the page-height CSS cap, taller than this pane.
    await waitFor(() => expect(box.style.maxHeight).toBe(`${400 - (120 + CLEARANCE_GAP_PX) - 16}px`))
  })
})
