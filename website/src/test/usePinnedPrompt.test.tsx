import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { pinCandidateKey, usePinnedPrompt } from '../pages/chat/usePinnedPrompt'
import { DEFAULT_PINNED_CARD_H, PINNED_BYLINE_H } from '../utils/pinnedPrompt'
import { beginPanelSlide, markSlideSettling } from '../utils/panelSlide'

/**
 * chat-core P5-d: the pinned-prompt geometry extracted from the main chat's
 * transcript controller into a host-agnostic hook. These tests pin the hook's
 * OWN contract — the part both ChatPage and ChatPane now share — at the seam
 * a layout-less DOM can still reach: hand-crafted rects on `[data-display-index]`
 * rows, the fold sentinel and the card.
 *
 *   1. it derives the pinned prompt from live geometry and the host's list,
 *   2. the per-scroll recompute coalesces to one animation frame,
 *   3. disabling drops the banner and re-enabling brings it back,
 *   4. the in-place jump glides the scroller to the target row minus the
 *      banner chrome (by live rect when mounted, by the host's estimate until
 *      then), and a user scroll aborts it.
 *
 * ChatPage's own virtualized jump stays covered by
 * useChatPageTranscriptEarlyController.coverage.test.tsx.
 */

interface QueuedFrame { id: number; cb: FrameRequestCallback }

let frames: QueuedFrame[] = []
let nextFrameId = 1
let clock = 0
let originalRaf: typeof requestAnimationFrame
let originalCancelRaf: typeof cancelAnimationFrame
let nowSpy: ReturnType<typeof vi.spyOn>
const detachedNodes: HTMLElement[] = []

const rect = (top: number, height: number): DOMRect => ({
  top, bottom: top + height, left: 0, right: 0, width: 0, height, x: 0, y: top, toJSON: () => ({}),
}) as DOMRect

function setRect(el: HTMLElement, top: number, height: number) {
  Object.defineProperty(el, 'getBoundingClientRect', { configurable: true, value: () => rect(top, height) })
}

function flushFrame(at: number) {
  const frame = frames.shift()
  expect(frame, 'expected a queued animation frame').toBeDefined()
  clock = at
  act(() => { frame!.cb(at) })
}

const message = (role: string, content: string, ts: string): ChatMessage => ({ role, content, cls: '', ts })
const single = (idx: number, role: string, content: string, meta?: ChatMessage['meta']): DisplayItem => ({
  kind: 'single', idx, msg: { ...message(role, content, `2026-09-08T00:00:0${idx}.000Z`), meta },
})

function mountGeometry(rowCount: number) {
  const scroller = document.createElement('div')
  const fold = document.createElement('div')
  const card = document.createElement('div')
  scroller.append(fold, card)
  const rows = Array.from({ length: rowCount }, (_, index) => {
    const row = document.createElement('div')
    row.dataset.displayIndex = String(index)
    scroller.append(row)
    return row
  })
  document.body.append(scroller)
  detachedNodes.push(scroller)

  setRect(scroller, 0, 400)
  setRect(fold, 100, 0)
  setRect(card, 104, 70)
  rows.forEach((row, index) => {
    // index 3 is the first row below the hand-off line; index 4 is the next
    // prompt, mounted far enough down that it does not push the pinned card.
    const top = [0, 50, 100, 160, 300][index] ?? (300 + index * 100)
    setRect(row, top, 40)
  })

  let scrollTop = 200
  Object.defineProperties(scroller, {
    clientHeight: { configurable: true, get: () => 200 },
    scrollHeight: { configurable: true, get: () => 2000 },
    scrollTop: { configurable: true, get: () => scrollTop, set: (next: number) => { scrollTop = next } },
  })
  return { scroller, fold, card, rows, get scrollTop() { return scrollTop } }
}

function renderPin(requiresMountedHandoff = false, liveEdgeAtTop = false) {
  const scrollerRef = { current: null as HTMLDivElement | null }
  const hook = renderHook(() => usePinnedPrompt({ scrollerRef, requiresMountedHandoff, liveEdgeAtTop }))
  return { ...hook, scrollerRef }
}

const ITEMS: DisplayItem[] = [
  single(0, 'user', 'first prompt'),
  single(1, 'assistant', 'first reply'),
  single(2, 'user', 'second prompt ![shot](/tmp/shot.png)'),
  single(3, 'assistant', 'second reply'),
  single(4, 'user', 'next prompt'),
]

beforeEach(() => {
  frames = []
  nextFrameId = 1
  clock = 0
  originalRaf = globalThis.requestAnimationFrame
  originalCancelRaf = globalThis.cancelAnimationFrame
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => {
    const id = nextFrameId++
    frames.push({ id, cb })
    return id
  }) as typeof requestAnimationFrame
  globalThis.cancelAnimationFrame = ((id: number) => { frames = frames.filter(f => f.id !== id) }) as typeof cancelAnimationFrame
  nowSpy = vi.spyOn(performance, 'now').mockImplementation(() => clock)
  Object.defineProperty(window, 'matchMedia', {
    writable: true, configurable: true,
    value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
  })
})

afterEach(() => {
  nowSpy.mockRestore()
  globalThis.requestAnimationFrame = originalRaf
  globalThis.cancelAnimationFrame = originalCancelRaf
  detachedNodes.splice(0).forEach(node => node.remove())
})

function wire(h: ReturnType<typeof renderPin>, g: ReturnType<typeof mountGeometry>, items = ITEMS) {
  act(() => {
    h.scrollerRef.current = g.scroller
    h.result.current.pinFoldRef.current = g.fold
    h.result.current.pinCardRef.current = g.card
    h.result.current.displayItemsRef.current = items
    h.result.current.onPinCollapsedHeight(60)
    h.result.current.updatePinnedPrompt()
  })
}

/** A row whose viewport rect tracks the scroller, the way a real one does. A
 *  fixture row with a STATIC rect reads as a destination that moves with every
 *  write — the animated-widget shape — which is the case the converge backstop
 *  exists for, not the normal landing. */
function trackScroll(el: HTMLElement, contentTop: number, height: number, g: { scrollTop: number }) {
  Object.defineProperty(el, 'getBoundingClientRect', {
    configurable: true,
    value: () => rect(contentTop - g.scrollTop, height),
  })
}

/** The host's steer when the target already sits in the DOM (or nowhere at
 *  all): nothing to mount, no estimate — the live row rect alone decides. */
const mountedSteer = { mountIndex: () => false, estimateRowTop: () => null }

describe('usePinnedPrompt (shared pinned-prompt geometry)', () => {
  it('pins the prompt above the fold, with its image sources, from live geometry', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({
      idx: 2,
      ts: ITEMS[2].msg.ts,
      text: 'second prompt',
      images: ['/tmp/shot.png'],
      push: 0,
      // The SETTLED resting height reported by the card (60 in `wire`), not the
      // live card rect (70). The push geometry is resting-height-derived so the
      // hover peek cannot feed its own push — see the peek test below.
      bannerH: 60,
    })
  })

  it('coalesces scroll recomputes to one animation frame', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    wire(h, g)
    act(() => {
      h.result.current.onScrollPin()
      h.result.current.onScrollPin()
      h.result.current.onScrollPin()
    })
    expect(frames).toHaveLength(1)
    flushFrame(16)
    expect(h.result.current.pinned?.idx).toBe(2)
  })

  it('holds the banner through a side-panel slide: an in-between layout never drops it for a frame', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    wire(h, g)
    expect(h.result.current.pinned?.idx).toBe(2)
    const end = beginPanelSlide()
    markSlideSettling(g.scroller, true)
    // The column rewraps: for one layout every row sits below the line, which
    // alone would drop the banner.
    g.rows.forEach((row, i) => setRect(row, 500 + i * 80, 40))
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.idx).toBe(2)
    act(() => { end() })
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.idx).toBe(2)
    // Settled: the place is put back, and the banner is worked out once.
    g.rows.forEach((row, i) => setRect(row, [0, 50, 100, 160, 300][i], 40))
    act(() => { markSlideSettling(g.scroller, false) })
    expect(h.result.current.pinned?.idx).toBe(2)
    // Settled for real: a layout that drops the banner now does.
    g.rows.forEach((row, i) => setRect(row, 500 + i * 80, 40))
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toBeNull()
  })

  it('drops the banner while disabled and re-derives it when re-enabled', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    wire(h, g)
    expect(h.result.current.pinned).not.toBeNull()
    act(() => {
      h.result.current.pinEnabledRef.current = false
      h.result.current.updatePinnedPrompt()
    })
    expect(h.result.current.pinned).toBeNull()
    act(() => {
      h.result.current.pinEnabledRef.current = true
      h.result.current.updatePinnedPrompt()
    })
    expect(h.result.current.pinned?.idx).toBe(2)
  })

  it('drops the banner when the mounted window starts below the hand-off line', () => {
    const h = renderPin(true)
    const g = mountGeometry(14)
    const items = Array.from({ length: 68 }, (_, index) => single(
      index,
      index % 2 === 0 ? 'user' : 'assistant',
      `Turn ${Math.floor(index / 2) + 1} ${index % 2 === 0 ? 'prompt' : 'response'}`,
    ))
    // A fast upward jump has moved the viewport to the start, but React has not
    // replaced the old tail window yet. Every mounted row is below the fold.
    g.rows.forEach((row, offset) => {
      row.dataset.displayIndex = String(54 + offset)
      setRect(row, 500 + offset * 80, 40)
    })

    wire(h, g, items)

    expect(h.result.current.pinned).toBeNull()
  })

  it('reports nothing pinned when no prompt sits above the hand-off line', () => {
    const h = renderPin()
    const g = mountGeometry(2)
    // Both rows fully below the hand-off line: the first row is the hand-off
    // row and there is no earlier prompt to pin.
    setRect(g.rows[0], 300, 40)
    setRect(g.rows[1], 350, 40)
    wire(h, g, [single(0, 'user', 'only prompt'), single(1, 'assistant', 'reply')])
    expect(h.result.current.pinned).toBeNull()
  })

  // The last turn's reply is taller than the viewport: once its top passes the
  // fold no row is left below the line. The banner must keep the prompt that reply
  // answers, not vanish while the reader is inside it.
  it.each([false, true])('keeps the prompt pinned while reading a final reply taller than the viewport (requiresMountedHandoff=%s)', (requiresMountedHandoff) => {
    const h = renderPin(requiresMountedHandoff)
    const g = mountGeometry(2)
    setRect(g.rows[0], -400, 380)
    setRect(g.rows[1], 60, 1800)
    wire(h, g, [single(0, 'user', 'long prompt'), single(1, 'assistant', 'long reply')])
    expect(h.result.current.pinned?.idx).toBe(0)
  })

  // Message HTML can carry `data-display-index` (the sanitizer admits arbitrary
  // `data-*`). A forged index inside the last MOUNTED row must not pass for the
  // list end: rows 2 and 3 are unmounted below, so the boundary is unknown and
  // nothing may be pinned. Counting the forged node would read the tail as the
  // end of the list and pin the unmounted prompt at idx 2.
  it.each([false, true])('ignores a data-display-index forged inside message content (requiresMountedHandoff=%s)', (requiresMountedHandoff) => {
    const h = renderPin(requiresMountedHandoff)
    const g = mountGeometry(2)
    setRect(g.rows[0], -400, 380)
    setRect(g.rows[1], 60, 1800)
    const forged = document.createElement('span')
    forged.dataset.displayIndex = '3'
    setRect(forged, 80, 20)
    g.rows[1].append(forged)
    wire(h, g, [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'reply with forged attribute'),
      single(2, 'user', 'later prompt'),
      single(3, 'assistant', 'later reply'),
    ])
    expect(h.result.current.pinned).toBeNull()
  })

  // The last display row is a PROMPT taller than the space below the fold — just
  // sent, no reply streamed yet. It must never become its own stand-in: the card
  // would fold down to its head and the prompt's tail could not be read.
  //
  // With the final row treated as the straddling hand-off row, the candidate is
  // the EARLIER prompt (idx 0) — and that card is then fully pushed out by the
  // incoming prompt, whose top has already risen past the fold
  // (`push >= pinPushTravel`), so nothing is pinned and the whole prompt stays
  // on screen. The defect to pin here is the alternative: treating the index as
  // one past the end makes the final row itself pinnable and reports idx 2.
  it.each([false, true])('never pins a tall final prompt as its own stand-in (requiresMountedHandoff=%s)', (requiresMountedHandoff) => {
    const h = renderPin(requiresMountedHandoff)
    const g = mountGeometry(3)
    setRect(g.rows[0], -900, 380)
    setRect(g.rows[1], -500, 500)
    setRect(g.rows[2], 40, 1200)
    wire(h, g, [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'first reply'),
      single(2, 'user', 'tall last prompt'),
    ])
    expect(h.result.current.pinned?.idx).not.toBe(2)
    expect(h.result.current.pinned).toBeNull()
  })

  it('pins nothing when every mounted row is above the line but rows below are unmounted', () => {
    const h = renderPin(true)
    const g = mountGeometry(2)
    setRect(g.rows[0], -400, 380)
    setRect(g.rows[1], 60, 1800)
    // Two more rows exist in the list but are not mounted: the boundary is unknown.
    wire(h, g, [
      single(0, 'user', 'long prompt'), single(1, 'assistant', 'long reply'),
      single(2, 'user', 'later prompt'), single(3, 'assistant', 'later reply'),
    ])
    expect(h.result.current.pinned).toBeNull()
  })

  it.each([
    { liveEdgeAtTop: true, expectedAnchor: 1 },
    { liveEdgeAtTop: false, expectedAnchor: 0 },
  ])('chooses the correct in-place jump anchor for consecutive prompts (liveEdgeAtTop=$liveEdgeAtTop)', ({ liveEdgeAtTop, expectedAnchor }) => {
    const h = renderPin(true, liveEdgeAtTop)
    const g = mountGeometry(3)
    const items: DisplayItem[] = [
      single(0, 'user', 'steer prompt', { steer: true }),
      single(1, 'user', 'original prompt'),
      single(2, 'assistant', 'reply'),
    ]
    const mountIndex = vi.fn(() => false)

    wire(h, g, items)
    act(() => {
      h.result.current.jumpToPinnedPromptInPlace(1, {
        mountIndex,
        estimateRowTop: () => null,
      })
    })

    expect(mountIndex).toHaveBeenCalledWith(expectedAnchor, { unionOnly: true })
  })

  it('glides the in-place jump to the target row minus the banner chrome, then converges', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    trackScroll(g.rows[2], 300, 40, g)
    wire(h, g)
    // Target row 2 sits at content y=300 while scrollTop=200 (viewport y=100),
    // so the raw landing is 300 minus the chrome: fold (100) +
    // pinPushTravel(bannerH 70 → 74) + 24px slack = 198 → 102.
    act(() => { h.result.current.jumpToPinnedPromptInPlace(2, mountedSteer) })
    expect(frames).toHaveLength(1)
    flushFrame(0)     // t=0: no movement yet
    expect(g.scrollTop).toBe(200)
    flushFrame(225)   // mid-travel: strictly between, i.e. a glide, not a teleport
    expect(g.scrollTop).toBeLessThan(200)
    expect(g.scrollTop).toBeGreaterThan(102)
    flushFrame(600)   // past the travel: on the goal, and STILL armed
    expect(g.scrollTop).toBe(102)
    expect(frames).toHaveLength(1)
    // Convergence: the goal must hold still for GLIDE_QUIET_MS across at least
    // two frames before the loop lets go.
    flushFrame(616)
    flushFrame(632)
    expect(frames).toHaveLength(1)
    flushFrame(900)
    expect(g.scrollTop).toBe(102)
    expect(frames).toHaveLength(0)
  })

  it('top-down layout: the landing clears the composer dock the scroller pads for, not a banner', () => {
    const scroller = document.createElement('div')
    scroller.style.paddingTop = '212px'
    document.body.appendChild(scroller)
    onTestFinished(() => scroller.remove())
    const scrollerRef = { current: scroller as HTMLDivElement | null }
    const top = renderHook(() => usePinnedPrompt({ scrollerRef, requiresMountedHandoff: true, liveEdgeAtTop: true }))
    expect(top.result.current.pinnedJumpChrome()).toBe(212 + 24)
    const bottom = renderHook(() => usePinnedPrompt({ scrollerRef, requiresMountedHandoff: true }))
    // No fold mounted: the default 48px fold plus banner travel and slack.
    expect(bottom.result.current.pinnedJumpChrome()).not.toBe(212 + 24)
  })

  it('aborts the in-place glide on user scroll intent', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    trackScroll(g.rows[2], 300, 40, g)
    wire(h, g)
    act(() => { h.result.current.jumpToPinnedPromptInPlace(2, mountedSteer) })
    flushFrame(0)
    expect(frames).toHaveLength(1)
    // A wheel event is user scroll intent (attachUserScrollIntent): the glide
    // must stop writing scrollTop, drop its queued frame and leave the reader
    // where they are.
    act(() => { g.scroller.dispatchEvent(new Event('wheel')) })
    expect(frames).toHaveLength(0)
    expect(g.scrollTop).toBe(200)
  })

  it('steers an absent target by estimate, glides, and lands below the banner chrome', () => {
    const h = renderPin()
    const g = mountGeometry(2)
    wire(h, g)
    const mountIndex = vi.fn(() => true)
    const estimateRowTop = vi.fn(() => 600)

    act(() => {
      h.result.current.jumpToPinnedPromptInPlace(2, { mountIndex, estimateRowTop })
    })

    expect(mountIndex).toHaveBeenCalledWith(2, { unionOnly: true })
    expect(estimateRowTop).toHaveBeenCalledWith(2)
    expect(frames).toHaveLength(1)
    flushFrame(0)
    expect(g.scrollTop).toBe(200)
    flushFrame(225)
    expect(g.scrollTop).toBeGreaterThan(200)
    expect(g.scrollTop).toBeLessThan(402)
    flushFrame(600)
    expect(g.scrollTop).toBe(402)
  })

  it('queues no frame when the target is neither mounted nor estimable', () => {
    const h = renderPin()
    const g = mountGeometry(2)
    wire(h, g, [single(0, 'user', 'a'), single(1, 'assistant', 'b')])
    // No row and no estimate: there is no goal to glide toward, so nothing is
    // armed (a goal lost mid-travel is runConvergingGlide's `lost` end instead).
    act(() => { h.result.current.jumpToPinnedPromptInPlace(7, mountedSteer) })
    expect(frames).toHaveLength(0)
  })

  it('keeps the in-place jump on its prompt when a page lands mid-glide and renumbers the rows', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    trackScroll(g.rows[2], 300, 40, g)
    wire(h, g)
    act(() => { h.result.current.jumpToPinnedPromptInPlace(2, mountedSteer) })
    flushFrame(0)
    flushFrame(225)

    // Three older rows land above: the prompt is row 5 now, 300px lower, and
    // row 2 is an older message that took its number.
    const older: DisplayItem[] = [0, 1, 2].map((i) => ({
      kind: 'single', idx: i, msg: message(i % 2 ? 'assistant' : 'user', `older ${i}`, `2026-09-07T00:00:0${i}.000Z`),
    }))
    act(() => {
      h.result.current.displayItemsRef.current = [...older, ...ITEMS.map((it, i) => ({ ...it, idx: i + 3 }) as DisplayItem)]
      g.rows.forEach((row, i) => { row.dataset.displayIndex = String(i + 3) })
      older.forEach((_, i) => {
        const row = document.createElement('div')
        row.dataset.displayIndex = String(i)
        trackScroll(row, 50 * i, 40, g)
        g.scroller.append(row)
      })
      trackScroll(g.rows[2], 600, 40, g)
    })

    // Run the glide out: its travel pays the moved goal back, then it converges.
    let at = 225
    while (frames.length && at < 5000) flushFrame((at += 16))
    expect(frames).toHaveLength(0)
    // The prompt's row top (600) minus the chrome (198), not the older row 2's.
    expect(g.scrollTop).toBe(402)
  })
})

/**
 * The pinned card grows past its resting size in two states — the hover peek and
 * the expansion — and `PinnedPrompt`'s `peek` is gated on `pushUp <= 0`. So if
 * the push geometry reads the LIVE card rect, the card's own growth decides
 * whether it is allowed to grow: peek grows the card, the taller card lengthens
 * `pinPushTravel`, the longer travel makes `push` positive, a positive push
 * closes the peek, the card shrinks, `push` returns to 0, and the peek reopens
 * under the still-resting pointer. Users saw the card flip between its one-line
 * and three-line heights for as long as the pointer stayed on it, and blink the
 * transcript row it hides. With macOS "Reduce motion" ON the height morph is
 * skipped, so each traversal costs one frame instead of 150ms and the throb
 * became a violent flicker.
 */
describe('usePinnedPrompt push geometry is resting-height-derived', () => {
  it('ignores a card grown by the peek, so the peek cannot close itself', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // The incoming prompt sits 80px below the fold: clear of the RESTING travel
    // (ROW_PAD_Y + 60 = 64) and inside the PEEKED one (ROW_PAD_Y + 105 = 109).
    // That band is where the oscillation lived.
    setRect(g.rows[4], 180, 40)
    // Card currently showing three lines because the pointer is resting on it.
    setRect(g.card, 104, 105)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, push: 0, bannerH: 60 })
  })

  it('still pushes the banner out on the incoming prompt, using the resting height', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // 40px below the fold: inside the resting travel of 64, so the card is
    // genuinely being pushed out and the push must be the remaining 24px.
    setRect(g.rows[4], 140, 40)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, push: 24, bannerH: 60 })
  })

  // The incoming-prompt lookup goes by index too. A forged `data-display-index`
  // in an EARLIER row's message content comes first in document order, so a
  // plain querySelector would measure it instead of the real row 4 (300px, clear
  // of the travel) and push the card out by 24px.
  it('measures the real incoming row, not a forged index earlier in the DOM', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    const forged = document.createElement('span')
    forged.dataset.displayIndex = '4'
    setRect(forged, 140, 40)
    g.rows[1].append(forged)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, push: 0, bannerH: 60 })
  })
})

/**
 * The fold stands in for the BUBBLE, not the row. UserMessage draws an action
 * strip (copy / copy link / pin / timestamp) under its bubble, and the hidden row
 * re-shows that strip in place (index.css `[data-pinned-standin]`), so the card
 * has to fold down to the bubble's bottom edge: a card reaching the ROW's bottom
 * would sit exactly over the controls the hand-off leaves visible.
 */
/** UserMessage's tree under a row: a `div[data-role="user"]` root whose direct
 *  children are the bubble and the `data-message-actions` strip. The hook scopes
 *  its probes to that root, so the fixture has to have it. */
function mountUserRow(row: HTMLElement) {
  const root = document.createElement('div')
  root.setAttribute('data-role', 'user')
  const bubble = document.createElement('div')
  bubble.className = 'message-bubble user-bubble'
  const strip = document.createElement('div')
  strip.setAttribute('data-message-actions', '')
  root.append(bubble, strip)
  row.append(root)
  return { root, bubble, strip }
}

describe('usePinnedPrompt leaves a tall bubble in place, then pins it at rest', () => {
  it('does not pin a tall prompt while its bubble still shows below the card', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // The pinned row (index 2) is a tall prompt whose top has crossed the fold
    // (fold at 100): row 60..460, bubble 64..430, then a 4px gap and the 26px
    // action strip UserMessage renders under the bubble (434..460).
    setRect(g.rows[2], 60, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, 64, 366)
    setRect(strip, 434, 26)
    setRect(g.rows[3], 460, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.scroller, 0, 600)
    wire(h, g)
    // Pinning here would hide the real bubble behind a card that shows only the
    // prompt's first lines, so the reader could not scroll through its middle.
    expect(h.result.current.pinned).toBeNull()
    // Scrolled on until the bubble's bottom (140) is above the card's resting
    // bottom (fold + 4 + 60 = 164): now the one-line card takes over.
    setRect(g.rows[2], -230, 400)
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.liveH, 'the card never folds').toBeUndefined()
    expect(h.result.current.pinned).toMatchObject({ idx: 2 })
  })

  it('keeps the strip uncovered once the card rests, while any of it is still below the card', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // The same row scrolled 290px further: bubble bottom at fold + 40 (140),
    // strip 144..170. The card has reached its 60px clamp — its resting bottom
    // is fold + 4 + 60 = 164 — so no live height is reported, yet 6px of the
    // strip still show below the card. Keyed on the fold, this is where copy /
    // copy-link / pin vanished under the pointer and the band went blank.
    setRect(g.rows[2], -230, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    // The card itself at its resting rect: the strip test reads the card's LIVE
    // bottom (the fixture's default card is 10px taller than the resting height
    // it reports, for the push tests above).
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(h.result.current.pinned?.liveH, 'the fold is over').toBeUndefined()
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true })
  })

  // Prompt 2 is pinned first, and its card reports a two-line height — the
  // image-only card shape. Then the reader scrolls on to prompt 4, whose card
  // must be gated on the seed height, not on the 90px the previous card
  // measured. Shared by the timestamped and the timestamp-less transcript below.
  function expectSeedHeightGate(items: DisplayItem[]) {
    const h = renderPin()
    const g = mountGeometry(6)
    wire(h, g, items)
    expect(h.result.current.pinned).toMatchObject({ idx: 2 })
    act(() => { h.result.current.onPinCollapsedHeight(90) })
    // Scroll on: prompt 4 is now the candidate. Its bubble's bottom sits at
    // 174, so 70px of it is left above the reply (174 - fold 100 - ROW_PAD_Y 4):
    // more than a fresh one-line card, less than the previous card's 90.
    setRect(g.rows[2], -400, 40)
    setRect(g.rows[3], -300, 40)
    setRect(g.rows[4], 60, 140)
    const { bubble } = mountUserRow(g.rows[4])
    setRect(bubble, 64, 110)
    setRect(g.rows[5], 800, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toBeNull()
    // Once only one line of it is left, its card takes over at the seed height.
    setRect(g.rows[4], 20, 140)
    setRect(bubble, 24, 110)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 4, bannerH: DEFAULT_PINNED_CARD_H })
  }

  it('gates a new prompt on the seed height, not the previous card\'s measured height', () => {
    expectSeedHeightGate([...ITEMS, single(5, 'assistant', 'next reply')])
  })

  it('gates a new prompt on the seed height across a hand-off between prompts that carry no `ts`', () => {
    // An import or a legacy log reads `ts` as '' on every message. The reset
    // keys the candidate on its index as well, so the hand-off from prompt 2 to
    // prompt 4 still brings the seed height back.
    const noTs = [...ITEMS, single(5, 'assistant', 'next reply')]
      .map(item => ({ ...item, msg: { ...item.msg, ts: '' } }))
    expectSeedHeightGate(noTs)
  })

  it('drops the mark on a later frame of the same pin, once the strip has slid under the card', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.rows[2], -230, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true })
    // 20px on: the strip's bottom (150) is above the card's resting bottom
    // (164), so the whole strip is under the card. The same message is still
    // pinned, so this is the same-message path of nextPinnedPromptState — the
    // flag has to be carried there or the marker stays stuck at `folding`.
    setRect(g.rows[2], -250, 400)
    setRect(bubble, -246, 366)
    setRect(strip, 124, 26)
    setRect(g.rows[3], 150, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.liveH, 'still at rest').toBeUndefined()
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: false })
  })

  it('flags the pinned mark above the strip once it is under the card', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // UserMessage renders the pinned mark between the bubble and the strip.
    // The mark (124..144) is wholly under the card's resting bottom (164) while
    // the strip (144..170) still shows 6px below it: the host re-shows the
    // strip alone, so the covered mark is not a Tab stop under the card.
    setRect(g.rows[2], -250, 420)
    const { root, bubble, strip } = mountUserRow(g.rows[2])
    const mark = document.createElement('button')
    mark.setAttribute('data-message-pinned-mark', '')
    root.insertBefore(mark, strip)
    setRect(bubble, -246, 366)
    setRect(mark, 124, 20)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(h.result.current.pinned?.liveH, 'the card rests').toBeUndefined()
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true, markCovered: true })
    // 30px back up, the mark (154..174) shows 10px below the card again.
    setRect(g.rows[2], -220, 420)
    setRect(bubble, -216, 366)
    setRect(mark, 154, 20)
    setRect(strip, 174, 26)
    setRect(g.rows[3], 200, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true, markCovered: false })
  })

  it('measures only the row\'s own strip and editing marker, never nodes inside the bubble', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // The strip test geometry above (real strip 144..170, 6px still uncovered),
    // plus a message body that carries the hooks itself. The sanitizer strips
    // them (MarkdownRenderer.reservedDataHooks.test.tsx), and the hook must not
    // rely on that alone: the probes read the root's own attribute and its
    // direct children, so a forged strip earlier in document order is not the
    // one measured and a forged editing marker does not drop the pin.
    setRect(g.rows[2], -230, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    const forgedEditing = document.createElement('span')
    forgedEditing.setAttribute('data-message-editing', '')
    const forgedStrip = document.createElement('div')
    forgedStrip.setAttribute('data-message-actions', '')
    bubble.append(forgedEditing, forgedStrip)
    // Wholly above the card's resting bottom (164): measured, it would read as
    // covered and hide the real strip's last pixels.
    setRect(forgedStrip, 0, 20)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true })
  })

  it('measures a steer bubble too, through the shared message-bubble hook', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.rows[2], 60, 400)
    // A steer's bubble carries `message-bubble` but not `user-bubble`.
    const bubble = document.createElement('div')
    bubble.className = 'message-bubble'
    g.rows[2].append(bubble)
    setRect(bubble, 88, 300)
    setRect(g.rows[3], 460, 40)
    setRect(g.rows[4], 900, 40)
    wire(h, g)
    // Its bottom (388) is far below the card: the real bubble stays readable.
    expect(h.result.current.pinned).toBeNull()
    // Scrolled until its bottom (150) is inside the card's resting box.
    setRect(g.rows[2], -178, 400)
    setRect(bubble, -150, 300)
    setRect(g.rows[3], 222, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 2 })
    expect(h.result.current.pinned?.liveH).toBeUndefined()
  })

  it('never takes a row that is being edited as the stand-in', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // UserMessage's editing render is a `data-role="user"` root carrying
    // `data-message-editing`, with a textarea where the bubble was — no
    // `.message-bubble` at all. The stand-in state would hide the whole row,
    // editor and Send included, so the hook leaves the row visible and shows no
    // card at all.
    const editor = document.createElement('div')
    editor.setAttribute('data-role', 'user')
    editor.setAttribute('data-message-editing', '')
    g.rows[2].append(editor)
    wire(h, g)
    expect(h.result.current.pinned).toBeNull()
  })

  it('reads the strip as covered from the card\'s own bottom once the card has grown over it', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // At the clamp with 6px of strip still below the card's RESTING bottom (164)
    // — the window where a pointer resting on the card opens the peek, or the
    // chevron expands it, and the card grows down over those pixels. The row
    // cannot show that growth; the card's own rect can. Peeked to three lines
    // the card runs 104..209, past the strip's bottom (170).
    setRect(g.rows[2], -230, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.card, 104, 105)
    wire(h, g)
    expect(h.result.current.pinned?.liveH, 'at rest').toBeUndefined()
    // The live read serves the strip flag alone: the push geometry still sees
    // the resting height (60), not the grown card.
    expect(h.result.current.pinned).toMatchObject({ idx: 2, push: 0, bannerH: 60, stripUncovered: false })
    // The peek closes: the same card back at its resting rect, and the 6px show.
    setRect(g.card, 104, 60)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true })
  })

  it('re-derives the flag when the card itself resizes, without waiting for a scroll', () => {
    // The peek and the expansion grow the card with no scroll to run the
    // recompute, so the hook observes the pinned card's size and re-runs it.
    const observed: Element[] = []
    let fire: (() => void) | null = null
    class RecordingResizeObserver {
      constructor(cb: ResizeObserverCallback) { fire = () => cb([], this as unknown as ResizeObserver) }
      observe(el: Element) { observed.push(el) }
      unobserve() {}
      disconnect() { fire = null }
    }
    const scope = globalThis as unknown as { ResizeObserver: unknown }
    const original = scope.ResizeObserver
    scope.ResizeObserver = RecordingResizeObserver
    try {
      const h = renderPin()
      const g = mountGeometry(5)
      setRect(g.rows[2], -230, 400)
      const { bubble, strip } = mountUserRow(g.rows[2])
      setRect(bubble, -226, 366)
      setRect(strip, 144, 26)
      setRect(g.rows[3], 170, 40)
      setRect(g.rows[4], 900, 40)
      setRect(g.card, 104, 60)
      wire(h, g)
      expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: true })
      // The scroller too: the card's ceiling is read off its box and padding,
      // which move on a resize no scroll reports (see the floor tests below).
      expect(observed, 'the pinned card and the scroller are what the hook observes').toEqual([g.card, g.scroller])
      // The pointer rests on the card: the peek grows it to three lines, over
      // the strip, and the observer's report is the only recompute there is.
      setRect(g.card, 104, 105)
      act(() => { fire?.() })
      expect(h.result.current.pinned).toMatchObject({ idx: 2, stripUncovered: false })
    } finally {
      scope.ResizeObserver = original
    }
  })
})

/**
 * The card lives in an overlay that is a sibling of the scroller and paints above
 * everything after it — the composer dock the main chat floats over the scroller's
 * bottom, a pane's in-flow composer — so nothing bounds it but this geometry. The
 * fold held a 30-line prompt's card at its full height and the expansion grew it
 * to 40vh plus an image strip; on a short pane both ran past the scroller and over
 * the input box (the reported bug: "the bubble is in the composer"). The ceiling is
 * the transcript FLOOR — the scroller's bottom less its bottom padding, which is
 * each host's own statement of where readable rows stop (the main chat pads by the
 * dock's height plus a clearance) — measured from the scroller rather than passed,
 * so the two can never be set apart.
 */
describe('usePinnedPrompt and the name above another sender\'s card', () => {
  // Fold at 100. Row 2 is the prompt, row 3 its reply, row 4 the next prompt.
  // Row 0 is an earlier prompt, so "row 2 has not handed over" reads as the
  // pin still being on row 0 (or on nothing), never on row 2.
  // `lead` is what the row puts above its bubble: 22 for a row that shows the
  // sender's name, 0 for a row in the middle of that person's run.
  function mountPrompt(top: number, { other, lead, bubbleH = 37 }: { other: boolean; lead: number; bubbleH?: number }) {
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.rows[0], -200, 40)
    setRect(g.rows[1], -150, 40)
    setRect(g.rows[2], top, 70 + lead)
    const { root, bubble, strip } = mountUserRow(g.rows[2])
    if (other) root.setAttribute('data-user-side', 'start')
    setRect(bubble, top + 4 + lead, bubbleH)
    setRect(strip, top + 4 + lead + bubbleH + 4, 26)
    setRect(g.rows[3], top + 70 + lead, 40)
    setRect(g.rows[4], 900, 40)
    setRect(g.scroller, 0, 600)
    // No card has reported yet, so the seed decides (`wire` reports one).
    act(() => {
      h.scrollerRef.current = g.scroller
      h.result.current.pinFoldRef.current = g.fold
      h.result.current.pinCardRef.current = g.card
      h.result.current.displayItemsRef.current = ITEMS
      h.result.current.updatePinnedPrompt()
    })
    return h
  }

  it('seeds a named card\'s resting height with the name, so the row hands over with its top on the fold', () => {
    // Row top on the fold: name on name, bubble (126..163) on the card's box.
    // The bubble's bottom is 59 under the card's top, more than the one-line
    // seed, so an unnamed seed left the row in the transcript here.
    const h = mountPrompt(100, { other: true, lead: PINNED_BYLINE_H })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, bannerH: DEFAULT_PINNED_CARD_H + PINNED_BYLINE_H })
  })

  it('keeps the one-line seed for the viewer\'s own row', () => {
    const h = mountPrompt(100, { other: false, lead: 0 })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, bannerH: DEFAULT_PINNED_CARD_H })
  })

  it('takes the card\'s own report over the seed once it arrives', () => {
    const h = mountPrompt(100, { other: true, lead: PINNED_BYLINE_H })
    act(() => { h.result.current.onPinCollapsedHeight(59); h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, bannerH: 59 })
  })

  it('hands a mid-run row over where its bubble meets the named card\'s box', () => {
    // No name on the row, so its bubble is on the box (fold + 4 + 22) while the
    // row top is still the name's height below the fold.
    expect(mountPrompt(100 + PINNED_BYLINE_H, { other: true, lead: 0 }).result.current.pinned).toMatchObject({ idx: 2 })
    // One pixel earlier the bubble has not reached the box yet.
    expect(mountPrompt(100 + PINNED_BYLINE_H + 1, { other: true, lead: 0 }).result.current.pinned?.idx).not.toBe(2)
  })

  it('gives no lead to a mid-run row too tall to pin yet, so the card before it finishes its push', () => {
    // A three-line bubble cannot pin until it has scrolled behind the band. With
    // a lead it would count as having reached the line and drop row 0's card.
    const h = mountPrompt(100 + PINNED_BYLINE_H, { other: true, lead: 0, bubbleH: 79 })
    expect(h.result.current.pinned).toMatchObject({ idx: 0 })
  })

  it('gives no lead to a row that shows the name itself, or to the viewer\'s own row', () => {
    expect(mountPrompt(101, { other: true, lead: PINNED_BYLINE_H }).result.current.pinned?.idx).not.toBe(2)
    expect(mountPrompt(101, { other: false, lead: 0 }).result.current.pinned?.idx).not.toBe(2)
  })

  it('ignores a forged sender mark inside the bubble', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.rows[0], -200, 40)
    setRect(g.rows[1], -150, 40)
    setRect(g.rows[2], 110, 70)
    const { bubble } = mountUserRow(g.rows[2])
    setRect(bubble, 114, 37)
    const forged = document.createElement('div')
    forged.setAttribute('data-role', 'user')
    forged.setAttribute('data-user-side', 'start')
    bubble.append(forged)
    setRect(g.rows[3], 180, 40)
    setRect(g.rows[4], 900, 40)
    wire(h, g)
    expect(h.result.current.pinned?.idx).not.toBe(2)
  })
})

describe('usePinnedPrompt caps the card at the transcript floor', () => {
  /** A tall prompt scrolled until its bubble's bottom (140) sits inside the
   *  card's resting box (fold + 4 + 60 = 164), so it is pinned at rest. */
  function mountTallFold(g: ReturnType<typeof mountGeometry>) {
    setRect(g.rows[2], -230, 400)
    const { bubble, strip } = mountUserRow(g.rows[2])
    setRect(bubble, -226, 366)
    setRect(strip, 144, 26)
    setRect(g.rows[3], 170, 40)
    setRect(g.rows[4], 900, 40)
    return { bubble, strip }
  }

  it('reports the ceiling: scroller bottom, less its bottom padding, less the card top', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    mountTallFold(g)
    wire(h, g)
    // Card top is fold + ROW_PAD_Y = 104; the scroller ends at 400 with no
    // padding → the card may be 296px at most.
    expect(h.result.current.pinned).toMatchObject({ idx: 2, maxH: 296 })
  })

  it('never reports a fold height for a tall prompt', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    mountTallFold(g)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2 })
    expect(h.result.current.pinned?.liveH).toBeUndefined()
  })

  it('takes the host\'s bottom padding off the floor — the dock the main chat pads for', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    mountTallFold(g)
    // ChatTranscriptView writes `paddingBottom: dockH + DOCK_CLEARANCE_PX` on the scroller;
    // here a 120px dock plus 16px clearance.
    g.scroller.style.paddingBottom = '136px'
    wire(h, g)
    // 400 − 136 = 264 floor, less the card top 104 → 160.
    expect(h.result.current.pinned).toMatchObject({ idx: 2, maxH: 160 })
  })

  it('reports a taller ceiling on a taller pane', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    mountTallFold(g)
    setRect(g.scroller, 0, 600)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, maxH: 496 })
  })

  it('re-attaches the observers across a hand-off between prompts that carry no `ts`', () => {
    // An import or a legacy log reads `ts` as '' on every message. Keyed on `ts`
    // alone, a hand-off from one such prompt to the next changed nothing the
    // observer effect was keyed on: the observer stayed on the previous card and
    // the new one was never watched, so a pane shrink left it over the composer
    // until the next scroll.
    const observed: Element[] = []
    class RecordingResizeObserver {
      constructor(_cb: ResizeObserverCallback) {}
      observe(el: Element) { observed.push(el) }
      unobserve() {}
      disconnect() {}
    }
    const scope = globalThis as unknown as { ResizeObserver: unknown }
    const original = scope.ResizeObserver
    scope.ResizeObserver = RecordingResizeObserver
    try {
      const h = renderPin()
      const g = mountGeometry(7)
      mountTallFold(g)
      const noTs = [...ITEMS, single(5, 'assistant', 'next reply'), single(6, 'user', 'last prompt')]
        .map(item => ({ ...item, msg: { ...item.msg, ts: '' } }))
      wire(h, g, noTs)
      expect(h.result.current.pinned).toMatchObject({ idx: 2 })
      expect(observed).toEqual([g.card, g.scroller])
      // The reader scrolls on: prompt 4 crosses the fold and row 5 is the first
      // row below it, so the pin hands over from prompt 2 to prompt 4.
      setRect(g.rows[2], -600, 400)
      setRect(g.rows[3], -200, 40)
      setRect(g.rows[4], 20, 40)
      setRect(g.rows[5], 160, 40)
      setRect(g.rows[6], 900, 40)
      act(() => { h.result.current.updatePinnedPrompt() })
      expect(h.result.current.pinned).toMatchObject({ idx: 4 })
      expect(observed, 'the effect re-ran for the new pin').toEqual([g.card, g.scroller, g.card, g.scroller])
    } finally {
      scope.ResizeObserver = original
    }
  })

  it('moves the ceiling with the scroller on the same message, with no scroll in between', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    mountTallFold(g)
    setRect(g.scroller, 0, 600)
    wire(h, g)
    expect(h.result.current.pinned).toMatchObject({ idx: 2, maxH: 496 })
    // The pane shrinks (a window resize, a dock growing a status bar). The
    // same-message path of nextPinnedPromptState must carry the new ceiling, or
    // the card keeps the old one until a different prompt pins.
    setRect(g.scroller, 0, 400)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned).toMatchObject({ idx: 2, maxH: 296 })
  })
})

/** A page hidden with `display: none` lays everything out at 0 and tells the
 *  observers so. Read as rows, that folds the card to nothing until it is shown. */
it('holds the pinned card while the page is hidden', () => {
  const h = renderPin()
  const g = mountGeometry(5)
  wire(h, g)
  const shown = h.result.current.pinned
  expect(shown).toMatchObject({ idx: 2 })
  for (const el of [g.scroller, g.fold, g.card, ...g.rows]) setRect(el, 0, 0)
  act(() => { h.result.current.updatePinnedPrompt() })
  expect(h.result.current.pinned).toEqual(shown)
})

/**
 * Reduced motion must remove the eased TRAVEL of the jump, not its convergence.
 * The landing is re-derived every frame because rows mount, images load and the
 * banner swaps DURING the jump — and the swap is caused by our own scroll write,
 * so it is only observable on the frame after it. Landing after a single frame
 * reads the geometry that was true BEFORE those shifts, which is the stale
 * landing (banner clipped or dropped) this self-driven glide replaced.
 */
describe('usePinnedPrompt in-place jump under reduced motion', () => {
  function reduceMotion() {
    Object.defineProperty(window, 'matchMedia', {
      writable: true, configurable: true,
      value: vi.fn().mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
    })
  }

  it('lands instantly, then keeps re-deriving until the landing stops moving', () => {
    reduceMotion()
    const h = renderPin()
    const g = mountGeometry(5)
    trackScroll(g.rows[2], 300, 40, g)
    wire(h, g)
    act(() => { h.result.current.jumpToPinnedPromptInPlace(2, mountedSteer) })

    // Frame 1: no eased ramp — straight to the goal. chrome = fold 100 +
    // pinPushTravel(70) 74 + 24 slack = 198, so 200 + 100 - 198 = 102.
    flushFrame(0)
    expect(g.scrollTop).toBe(102)
    // ...and the loop is STILL armed. This is the fix: a single frame cannot see
    // the banner swap its own write causes.
    expect(frames).toHaveLength(1)

    // The banner that pins mid-jump is taller than the one we reserved for.
    setRect(g.card, 104, 120)
    // chrome = 100 + (4 + 120) + 24 = 248, row top = 300 - 102 = 198.
    flushFrame(16)
    expect(g.scrollTop).toBe(52)

    // Nothing moves any more; the loop lets go once the goal has been quiet for
    // GLIDE_QUIET_MS (timed from the last change at 16ms) over ≥ 2 frames.
    flushFrame(32)
    flushFrame(48)
    expect(g.scrollTop).toBe(52)
    expect(frames).toHaveLength(1)
    flushFrame(300)
    expect(g.scrollTop).toBe(52)
    expect(frames).toHaveLength(0)
  })

  it('stops at the converge backstop when the landing never settles', () => {
    reduceMotion()
    const h = renderPin()
    const g = mountGeometry(5)
    // Row rect does NOT track the scroller, so the derived goal keeps moving —
    // the animated-widget case. The wall-clock bound must still end the loop.
    wire(h, g)
    act(() => { h.result.current.jumpToPinnedPromptInPlace(2, mountedSteer) })
    flushFrame(0)
    expect(frames).toHaveLength(1)
    flushFrame(1990)
    expect(frames).toHaveLength(1)
    flushFrame(2000)
    expect(frames).toHaveLength(0)
  })
})

describe('pinCandidateKey (the identity the reset and the card\'s promptKey share)', () => {
  it('changes with the index alone, so prompts with no ts and the same text are told apart', () => {
    expect(pinCandidateKey(4, undefined)).not.toBe(pinCandidateKey(6, undefined))
    expect(pinCandidateKey(4, undefined)).toBe(pinCandidateKey(4, ''))
  })

  it('changes with the ts alone, so a prompt replaced in place at one index is a new identity', () => {
    expect(pinCandidateKey(4, 'a')).not.toBe(pinCandidateKey(4, 'b'))
    expect(pinCandidateKey(4, 'a')).toBe(pinCandidateKey(4, 'a'))
  })
})

describe('usePinnedPrompt publishes the transcript top inset for sticky code headers', () => {
  it('writes the fold plus the pinned card, and only the fold once nothing is pinned', () => {
    const h = renderPin()
    const g = mountGeometry(5)
    // A collapsed card measures what it reports as its collapsed height.
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(h.result.current.pinned?.bannerH).toBe(60)
    // Fold 100px below the scroller's top; the card's settled 60px sits between
    // the band's 4px paddings, so the mask ends 168px down.
    expect(g.scroller.dataset.transcriptTopInset).toBe('168px')
    act(() => {
      h.result.current.pinEnabledRef.current = false
      h.result.current.updatePinnedPrompt()
    })
    expect(h.result.current.pinned).toBeNull()
    expect(g.scroller.dataset.transcriptTopInset).toBe('100px')
  })

  it('follows an expanded card down, so its mask never covers a stuck header', () => {
    // Expanding leaves the collapsed `bannerH` alone (push and hand-off read
    // it), but the mask grows with the card, so the inset must too.
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.card, 104, 60)
    wire(h, g)
    setRect(g.card, 104, 200)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.bannerH).toBe(60)
    expect(g.scroller.dataset.transcriptTopInset).toBe('308px')
  })

  it('rises with a card the next prompt is pushing up, so no gap opens under it', () => {
    // The push moves the card and shrinks the band's mask from the bottom by
    // the same amount, so the stop line has to come up with it.
    const h = renderPin()
    const g = mountGeometry(5)
    setRect(g.card, 104, 60)
    wire(h, g)
    // The next prompt's top is 40px below the fold, inside the card's 64px
    // travel, so it pushes the card 24px up.
    setRect(g.rows[4], 140, 40)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(h.result.current.pinned?.idx).toBe(2)
    expect(h.result.current.pinned?.push).toBe(24)
    expect(g.scroller.dataset.transcriptTopInset).toBe('144px')
  })

  it('writes the property on the code headers that stick in the scroller, never on the scroller', () => {
    // On the scroller the property was inherited by every mounted row, so each
    // write while the pinned prompt moved restyled all of them mid-scroll. The
    // scroller carries the value as an attribute no selector reads; only the
    // headers CodeBlock marked as sticking in it carry the property.
    const h = renderPin()
    const g = mountGeometry(5)
    const stuck = document.createElement('div')
    stuck.setAttribute('data-transcript-sticky-header', '')
    const nested = document.createElement('div')
    g.rows[1].append(stuck, nested)
    setRect(g.card, 104, 60)
    const styleBefore = g.scroller.getAttribute('style')
    wire(h, g)
    expect(stuck.style.getPropertyValue('--mc-transcript-top-inset')).toBe('168px')
    expect(nested.style.getPropertyValue('--mc-transcript-top-inset')).toBe('')
    expect(g.scroller.style.getPropertyValue('--mc-transcript-top-inset')).toBe('')
    expect(g.scroller.getAttribute('style')).toBe(styleBefore)
    // The card expanding moves the line; the header follows in the same call.
    setRect(g.card, 104, 200)
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(stuck.style.getPropertyValue('--mc-transcript-top-inset')).toBe('308px')
    expect(g.scroller.getAttribute('style')).toBe(styleBefore)
  })

  it('writes it on a scroller that mounts while nothing is pinned', () => {
    // The main chat swaps the welcome hero for a fresh scroller when a
    // conversation starts, with pinning off, so nothing pinned changes.
    const h = renderPin()
    const g = mountGeometry(5)
    act(() => {
      h.result.current.pinEnabledRef.current = false
      h.scrollerRef.current = g.scroller
      h.result.current.pinFoldRef.current = g.fold
      h.result.current.displayItemsRef.current = ITEMS
      h.result.current.updatePinnedPrompt()
    })
    expect(h.result.current.pinned).toBeNull()
    expect(g.scroller.dataset.transcriptTopInset).toBe('100px')
  })

  it('top-down layout: publishes the line past the scroller top padding the dock strip takes', () => {
    // A sticky `top` counts from inside the scroller's top padding, and in
    // top-down that padding is the composer dock. Publishing the fold as is put
    // the stop line a whole fold below the dock.
    const h = renderPin(false, true)
    const g = mountGeometry(5)
    g.scroller.style.paddingTop = '40px'
    const stuck = document.createElement('div')
    stuck.setAttribute('data-transcript-sticky-header', '')
    g.rows[1].append(stuck)
    setRect(g.card, 104, 60)
    wire(h, g)
    // The 168px mask less the 40px padding.
    expect(g.scroller.dataset.transcriptTopInset).toBe('128px')
    expect(stuck.style.getPropertyValue('--mc-transcript-top-inset')).toBe('128px')
    act(() => {
      h.result.current.pinEnabledRef.current = false
      h.result.current.updatePinnedPrompt()
    })
    // The 100px fold less the 40px padding.
    expect(g.scroller.dataset.transcriptTopInset).toBe('60px')
    expect(stuck.style.getPropertyValue('--mc-transcript-top-inset')).toBe('60px')
    // A dock strip deeper than the fold leaves nothing past the padding.
    g.scroller.style.paddingTop = '130px'
    act(() => { h.result.current.updatePinnedPrompt() })
    expect(g.scroller.dataset.transcriptTopInset).toBe('0px')
    expect(stuck.style.getPropertyValue('--mc-transcript-top-inset')).toBe('0px')
  })

  it('bottom layout: keeps the fold as published, whatever the scroller top padding', () => {
    // The pane pays its host band (12 + topInset) as top padding in the bottom
    // layout as well; that value is unchanged by the top-down fix.
    const h = renderPin(false, false)
    const g = mountGeometry(5)
    g.scroller.style.paddingTop = '40px'
    setRect(g.card, 104, 60)
    wire(h, g)
    expect(g.scroller.dataset.transcriptTopInset).toBe('168px')
    act(() => {
      h.result.current.pinEnabledRef.current = false
      h.result.current.updatePinnedPrompt()
    })
    expect(g.scroller.dataset.transcriptTopInset).toBe('100px')
  })
})
