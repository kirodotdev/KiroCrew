import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import {
  useChatPageTranscriptEarlyController,
} from '../pages/chat/useChatPageTranscriptController'

/**
 * The early transcript controller owns DOM-driven pin geometry and the two
 * pinned-prompt jump modes, none of which a full ChatPage mount under happy-dom
 * (no layout) can reach.  Keep this test at that seam: a full ChatPage mount
 * hides these callbacks behind the virtualizer, while the real hook below keeps
 * the rAF/geometry behaviour under test.
 */

interface QueuedFrame {
  id: number
  cb: FrameRequestCallback
}

let frames: QueuedFrame[] = []
let nextFrameId = 1
let clock = 0
let originalRaf: typeof requestAnimationFrame
let originalCancelRaf: typeof cancelAnimationFrame
let nowSpy: ReturnType<typeof vi.spyOn>
const detachedNodes: HTMLElement[] = []

const rect = (top: number, height: number): DOMRect => ({
  top,
  bottom: top + height,
  left: 0,
  right: 0,
  width: 0,
  height,
  x: 0,
  y: top,
  toJSON: () => ({}),
}) as DOMRect

function setRect(el: HTMLElement, top: number, height: number) {
  Object.defineProperty(el, 'getBoundingClientRect', {
    configurable: true,
    value: () => rect(top, height),
  })
}

/** A row whose viewport rect tracks the scroller, the way a real one does. */
function trackScroll(el: HTMLElement, contentTop: number, height: number, g: { scrollTop: number }) {
  Object.defineProperty(el, 'getBoundingClientRect', {
    configurable: true,
    value: () => rect(contentTop - g.scrollTop, height),
  })
}

function flushFrame(at: number) {
  const frame = frames.shift()
  expect(frame, 'expected a queued animation frame').toBeDefined()
  clock = at
  act(() => { frame!.cb(at) })
}

const message = (role: string, content: string, ts: string): ChatMessage => ({
  role,
  content,
  cls: '',
  ts,
})

const single = (idx: number, role: string, content: string, meta?: ChatMessage['meta']): DisplayItem => ({
  kind: 'single',
  idx,
  msg: { ...message(role, content, `2026-08-30T00:00:0${idx}.000Z`), meta },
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
    // index 3 is the first row below the handoff line; index 4 is the next
    // prompt, mounted far enough down that it does not push the pinned card.
    const top = [0, 50, 100, 160, 300][index] ?? (300 + index * 100)
    setRect(row, top, 40)
  })

  let scrollTop = 200
  Object.defineProperties(scroller, {
    clientHeight: { configurable: true, get: () => 200 },
    scrollHeight: { configurable: true, get: () => 2000 },
    scrollTop: {
      configurable: true,
      get: () => scrollTop,
      set: (next: number) => { scrollTop = next },
    },
  })

  return {
    scroller,
    fold,
    card,
    rows,
    get scrollTop() { return scrollTop },
  }
}

function renderEarly(
  mountIndex: (index: number) => boolean = () => false,
  estimateRowTop: (index: number) => number | null = () => null,
  topDown = false,
) {
  const vGetFollowRef = { current: () => false }
  const slotRunningRef = { current: false }
  const mountIndexRef = { current: vi.fn(mountIndex) }
  const estimateRowTopRef = { current: vi.fn(estimateRowTop) }
  const scrollerRef = { current: null as HTMLDivElement | null }
  const vScrollToBottomRef = { current: vi.fn() }
  const scrollToDisplayIndex = vi.fn()
  const hook = renderHook(() => useChatPageTranscriptEarlyController({
    activeTip: null,
    mountIndexRef,
    estimateRowTopRef,
    scrollerRef: scrollerRef as never,
    scrollToDisplayIndex: scrollToDisplayIndex as never,
    slotRunningRef,
    vGetFollowRef,
    vScrollToBottomRef,
    topDown,
  }))
  return { ...hook, vGetFollowRef, mountIndexRef, estimateRowTopRef, scrollerRef, vScrollToBottomRef, scrollToDisplayIndex }
}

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
  globalThis.cancelAnimationFrame = ((id: number) => {
    frames = frames.filter(frame => frame.id !== id)
  }) as typeof cancelAnimationFrame
  nowSpy = vi.spyOn(performance, 'now').mockImplementation(() => clock)
})

afterEach(() => {
  nowSpy.mockRestore()
  globalThis.requestAnimationFrame = originalRaf
  globalThis.cancelAnimationFrame = originalCancelRaf
  detachedNodes.splice(0).forEach(node => node.remove())
})

describe('useChatPageTranscriptEarlyController pinned prompt coverage', () => {
  it('skips a machine opener behind the fold, pins the user prompt above it, and throttles scroll recomputes', () => {
    // The nudge at index 2 is the row that has scrolled behind the band, but a
    // machine opener is never a pin candidate: the walk continues up to the
    // user's own prompt at index 0 (utils/pinnedPrompt isPrompt).
    const { result, scrollerRef } = renderEarly()
    const geometry = mountGeometry(5)
    const items: DisplayItem[] = [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'first reply'),
      single(2, 'nudge', '[auto-nudge cycle 2]\ninspect the latest logs'),
      single(3, 'assistant', 'second reply'),
      single(4, 'user', 'next prompt'),
    ]

    act(() => {
      scrollerRef.current = geometry.scroller
      result.current.pinFoldRef.current = geometry.fold
      result.current.pinCardRef.current = geometry.card
      result.current.displayItemsRef.current = items
      result.current.onPinCollapsedHeight(60)
      result.current.updatePinnedPrompt()
    })

    expect(result.current.pinned).toMatchObject({
      idx: 0,
      raw: 'first prompt',
      full: 'first prompt',
      push: 0,
      // The height reported by `onPinCollapsedHeight` (60), not the live card
      // rect (70): the push geometry is derived from the card's SETTLED resting
      // height so a card grown by the hover peek cannot feed its own push. See
      // usePinnedPrompt.test.tsx.
      bannerH: 60,
    })

    act(() => {
      result.current.onScrollPin()
      result.current.onScrollPin()
    })
    expect(frames).toHaveLength(1)
    flushFrame(16)
    expect(result.current.pinned?.idx).toBe(0)
  })

  it.each([
    { topDown: true, expectedAnchor: 1 },
    { topDown: false, expectedAnchor: 0 },
  ])('chooses the correct jump anchor for consecutive prompts (topDown=$topDown)', ({ topDown, expectedAnchor }) => {
    const h = renderEarly(() => false, () => null, topDown)
    const geometry = mountGeometry(3)
    const items: DisplayItem[] = [
      single(0, 'user', 'steer prompt', { steer: true }),
      single(1, 'user', 'original prompt'),
      single(2, 'assistant', 'reply'),
    ]

    act(() => {
      h.scrollerRef.current = geometry.scroller
      h.result.current.pinFoldRef.current = geometry.fold
      h.result.current.pinCardRef.current = geometry.card
      h.result.current.displayItemsRef.current = items
      h.result.current.scrollToPinnedPrompt(1)
    })

    expect(h.mountIndexRef.current).toHaveBeenCalledWith(expectedAnchor, { unionOnly: true })
  })

  it('glides a near pinned jump after the unioned rows measure, then converges on the landing', () => {
    const near = renderEarly(() => false)
    const nearGeometry = mountGeometry(3)
    const items: DisplayItem[] = [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'reply'),
      single(2, 'user', 'target prompt'),
    ]
    act(() => {
      near.scrollerRef.current = nearGeometry.scroller
      near.result.current.pinFoldRef.current = nearGeometry.fold
      near.result.current.pinCardRef.current = nearGeometry.card
      // Content top 500: viewport y=300 at scrollTop 200. Landing = 500 minus
      // the chrome (fold 100 + pinPushTravel(70) 74 + 24 slack = 198) = 302.
      trackScroll(nearGeometry.rows[2], 500, 40, nearGeometry)
      near.result.current.displayItemsRef.current = items
      near.result.current.onPinCollapsedHeight(60)
      near.result.current.scrollToPinnedPrompt(2)
    })
    // A near target unions the window; nothing is replaced.
    expect(near.mountIndexRef.current).toHaveBeenCalledWith(2, { unionOnly: true })

    // Three stable observations of the unioned row enter the glide.
    flushFrame(0)
    flushFrame(16)
    flushFrame(32)
    expect(nearGeometry.scrollTop).toBe(200)
    flushFrame(257)   // mid-travel: between, so a glide rather than a teleport
    expect(nearGeometry.scrollTop).toBeGreaterThan(200)
    expect(nearGeometry.scrollTop).toBeLessThan(302)
    flushFrame(482)   // travel over: on the goal, loop still armed to converge
    expect(nearGeometry.scrollTop).toBe(302)
    expect(frames).toHaveLength(1)
    flushFrame(498)
    flushFrame(514)
    flushFrame(750)   // quiet for GLIDE_QUIET_MS over ≥ 2 frames: settled
    expect(nearGeometry.scrollTop).toBe(302)
    expect(frames).toHaveLength(0)
    expect(near.scrollToDisplayIndex).not.toHaveBeenCalled()
  })

  it('glides a far pinned jump toward the height-index estimate instead of teleporting', () => {
    // The target row is NOT mounted (the fixture holds rows 0-1 only) and the
    // virtualizer reports it far. The jump must not replace the window and must
    // not teleport: it steers by the estimate the virtualizer supplies, moving
    // through intermediate positions, and converges once the goal holds still.
    const far = renderEarly(() => true, (index) => (index === 2 ? 1500 : null))
    const farGeometry = mountGeometry(2)
    const items: DisplayItem[] = [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'reply'),
      single(2, 'user', 'target prompt'),
    ]
    act(() => {
      far.scrollerRef.current = farGeometry.scroller
      far.result.current.pinFoldRef.current = farGeometry.fold
      far.result.current.pinCardRef.current = farGeometry.card
      far.result.current.displayItemsRef.current = items
      far.result.current.onPinCollapsedHeight(60)
      far.result.current.scrollToPinnedPrompt(2)
    })
    expect(far.mountIndexRef.current).toHaveBeenCalledWith(2, { unionOnly: true })
    expect(far.estimateRowTopRef.current).toHaveBeenCalledWith(2)

    // Estimate 1500 minus the chrome (198) = 1302, inside the 1800 max.
    flushFrame(0)
    expect(farGeometry.scrollTop).toBe(200)
    flushFrame(225)
    expect(farGeometry.scrollTop).toBeGreaterThan(200)
    expect(farGeometry.scrollTop).toBeLessThan(1302)
    flushFrame(450)
    expect(farGeometry.scrollTop).toBe(1302)
    expect(frames).toHaveLength(1)
    flushFrame(466)
    flushFrame(482)
    flushFrame(720)
    expect(farGeometry.scrollTop).toBe(1302)
    expect(frames).toHaveLength(0)
    // The old far path: an instant scroll through the mounted-row poll.
    expect(far.scrollToDisplayIndex).not.toHaveBeenCalled()
  })

  it('keeps a far pinned jump on its prompt when a page lands mid-glide and renumbers the rows', () => {
    // The prompt is row 2 when the jump starts. Three older rows land during the
    // travel and it becomes row 5, which the height index places 500px lower. A
    // glide that kept steering for row 2 would settle on the older row that took
    // that number.
    const estimates: Record<number, number> = { 2: 900, 5: 1400 }
    const far = renderEarly(() => true, (index) => estimates[index] ?? null)
    const geometry = mountGeometry(2)
    const items: DisplayItem[] = [
      single(0, 'user', 'first prompt'),
      single(1, 'assistant', 'reply'),
      single(2, 'user', 'target prompt'),
    ]
    const older: DisplayItem[] = [0, 1, 2].map((idx) => ({
      kind: 'single',
      idx,
      msg: message('assistant', `older ${idx}`, `2026-08-29T00:00:0${idx}.000Z`),
    }))
    act(() => {
      far.scrollerRef.current = geometry.scroller
      far.result.current.pinFoldRef.current = geometry.fold
      far.result.current.pinCardRef.current = geometry.card
      far.result.current.displayItemsRef.current = items
      far.result.current.onPinCollapsedHeight(60)
      far.result.current.scrollToPinnedPrompt(2)
    })
    flushFrame(0)
    act(() => { far.result.current.displayItemsRef.current = [...older, ...items] })
    for (let t = 16; frames.length > 0 && t < 4000; t += 16) flushFrame(t)
    // Estimate 1400 minus the chrome (198).
    expect(geometry.scrollTop).toBe(1202)
    expect(far.estimateRowTopRef.current).toHaveBeenLastCalledWith(5)
  })

  it('answers false and moves nothing for a message no row on screen draws', () => {
    const early = renderEarly(() => true, () => 600)
    const geometry = mountGeometry(2)
    act(() => {
      early.scrollerRef.current = geometry.scroller
      early.result.current.displayItemsRef.current = [single(0, 'user', 'first prompt'), single(1, 'assistant', 'reply')]
    })
    const elsewhere = message('user', 'not on screen', '2026-08-31T00:00:00.000Z')
    let answer = true
    act(() => { answer = early.result.current.navToMessage(elsewhere, { behavior: 'auto', align: 'center' }) })
    expect(answer).toBe(false)
    expect(early.mountIndexRef.current).not.toHaveBeenCalled()
    expect(frames).toHaveLength(0)
    expect(geometry.scrollTop).toBe(200)
  })
})

// happy-dom has no layout, so a real ResizeObserver never fires. This one
// records what it observes, and a test fires it for one target.
class BandResizeObserver {
  static all: BandResizeObserver[] = []
  readonly targets = new Set<Element>()
  constructor(readonly cb: ResizeObserverCallback) { BandResizeObserver.all.push(this) }
  observe(t: Element) { this.targets.add(t) }
  unobserve(t: Element) { this.targets.delete(t) }
  disconnect() { this.targets.clear() }
}
const bandObserved = (t: Element) => BandResizeObserver.all.some(o => o.targets.has(t))
const fireBandResize = (t: Element) => { for (const o of BandResizeObserver.all) if (o.targets.has(t)) o.cb([], o as unknown as ResizeObserver) }

// Top-down, the chat page's status band is a `dock-inert` scroll box. At the
// dock's cap it can hold its floor height while a bar mounts in it, so a mark
// read from the band's own resizes alone would stay stale.
describe('useChatPageTranscriptEarlyController top-down status band overflow mark', () => {
  let realResizeObserver: typeof ResizeObserver
  beforeEach(() => {
    realResizeObserver = globalThis.ResizeObserver
    BandResizeObserver.all = []
    globalThis.ResizeObserver = BandResizeObserver as unknown as typeof ResizeObserver
  })
  afterEach(() => { globalThis.ResizeObserver = realResizeObserver })

  it('re-marks the band when a bar mounts, resizes or unmounts while the band keeps its height', async () => {
    const { result } = renderEarly(() => false, () => null, true)
    const band = document.createElement('div')
    const bar = document.createElement('div')
    band.appendChild(bar)
    document.body.appendChild(band)
    detachedNodes.push(band)
    const h = { scroll: 11, client: 11 }
    Object.defineProperty(band, 'scrollHeight', { configurable: true, get: () => h.scroll })
    Object.defineProperty(band, 'clientHeight', { configurable: true, get: () => h.client })

    act(() => { result.current.composerBandRef(band as HTMLDivElement) })
    fireBandResize(band)
    expect(band.dataset.overflowing).toBe('false')
    // The band holds its 11px floor; only the bar reports its growth.
    h.scroll = 60
    fireBandResize(bar)
    expect(band.dataset.overflowing).toBe('true')
    // A bar that mounts resizes nothing already observed: the mount re-marks.
    h.scroll = 11
    fireBandResize(bar)
    const queued = document.createElement('div')
    h.scroll = 90
    band.appendChild(queued)
    await waitFor(() => expect(band.dataset.overflowing).toBe('true'))
    expect(bandObserved(queued)).toBe(true)
    // So does one that unmounts.
    h.scroll = 11
    queued.remove()
    await waitFor(() => expect(band.dataset.overflowing).toBe('false'))
    expect(bandObserved(queued)).toBe(false)

    act(() => { result.current.composerBandRef(null) })
    expect(bandObserved(band)).toBe(false)
    expect(bandObserved(bar)).toBe(false)
  })
})
