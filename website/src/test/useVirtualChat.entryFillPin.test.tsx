/**
 * A session that opened at the bottom stays there while its overscan fills.
 *
 * While the entry fill runs, a row mounting above the reader lands at its real
 * height, and the engine's scroll anchoring moves scrollTop by that row's
 * estimate error. Nobody scrolled, so that move must not read as the reader
 * leaving the bottom: the height-sync consumer's pre-paint re-pin keeps them at
 * the end. Without that, a 3000-row session opened ~3,300 px above its last row.
 * Once the reader has given input (wheel, touch, a scrolling key, a scrollbar
 * grab), the rule is off and their position decides, as everywhere else.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import type { RefObject } from 'react'
import { useVirtualChat, type UseVirtualChatOptions } from '../hooks/virtualizer/useVirtualChat'
import { ENTRY_FILL_MAX_MS } from '../hooks/virtualizer/windowRange'

interface Geom { scrollTop: number; scrollHeight: number; clientHeight: number }

const VIEW = 400

function makeScroller(initial: Geom) {
  const el = document.createElement('div')
  const state: Geom = { ...initial }
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => state.scrollTop,
    set: (v: number) => { state.scrollTop = v },
  })
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => state.scrollHeight })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => state.clientHeight })
  // A 15 px scrollbar band at the right edge, for the scrollbar grab.
  Object.defineProperty(el, 'clientWidth', { configurable: true, get: () => 375 })
  ;(el as unknown as { scrollTo: (o: { top: number }) => void }).scrollTo = (o) => { state.scrollTop = o.top }
  el.getBoundingClientRect = () => ({ top: 0, bottom: VIEW, left: 0, right: 390, width: 390, height: VIEW, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
  return { el, state }
}

interface Item { id: string }
const getKey = (it: Item) => it.id
const mkItems = (n: number): Item[] => Array.from({ length: n }, (_, i) => ({ id: `m${i}` }))

describe('useVirtualChat: the entry fill keeps a session that opened at the bottom pinned', () => {
  let origRaf: typeof requestAnimationFrame
  beforeEach(() => {
    localStorage.clear()
    origRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { cb(0); return 0 }) as typeof requestAnimationFrame
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
    globalThis.requestAnimationFrame = origRaf
  })

  /** An idle session (no turn running, as on most opens) whose page lands
   *  while the reader follows the tail: the landing arms the entry fill. */
  function openAtBottom(sessionId: string) {
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: VIEW, clientHeight: VIEW })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const props: UseVirtualChatOptions<Item> = {
      items: [], sessionId, getKey, externalScrollerRef: ref, followOutput: true, runActive: false,
    }
    const view = renderHook((p: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(p), { initialProps: props })
    state.scrollHeight = 5000
    act(() => { view.rerender({ ...props, items: mkItems(30) }) })
    expect(state.scrollTop).toBe(5000 - VIEW)
    expect(view.result.current.getFollow()).toBe(true)
    return { el, state, view }
  }

  /** A row above the reader settles 7 px shorter: anchoring moves scrollTop by
   *  the same 7 px, and in the same reprice the content below grows by 50. The
   *  height sync that measurement scheduled then commits. */
  function settleRowAbove(t: ReturnType<typeof openAtBottom>, index = 5) {
    const node = document.createElement('div')
    Object.defineProperty(node, 'offsetHeight', { configurable: true, get: () => 250 })
    node.getBoundingClientRect = () =>
      ({ top: 100, bottom: 350, left: 0, right: 390, width: 390, height: 250, x: 0, y: 100, toJSON: () => ({}) }) as DOMRect
    act(() => { t.view.result.current.measureRef(index)(node) })
    t.state.scrollTop -= 7
    t.state.scrollHeight += 50
    const moved = t.state.scrollTop
    act(() => { vi.advanceTimersByTime(120) })
    return moved
  }

  it('keeps following and re-pins to the new bottom when nothing was input', () => {
    const t = openAtBottom('entry-fill-pin-still')
    settleRowAbove(t)
    expect(t.state.scrollTop).toBe(t.state.scrollHeight - VIEW)
    expect(t.view.result.current.getFollow()).toBe(true)
  })

  it('leaves a smooth scroll to the bottom in flight to finish on its own', () => {
    const t = openAtBottom('entry-fill-pin-smooth')
    // A smooth scroll only starts here: the glide moves scrollTop over later
    // frames, so the mock records it and leaves the position alone.
    const smooth: number[] = []
    ;(t.el as unknown as { scrollTo: (o: { top: number; behavior?: string }) => void }).scrollTo = (o) => {
      if (o.behavior === 'smooth') smooth.push(o.top)
      else t.state.scrollTop = o.top
    }
    t.state.scrollHeight += 600
    // The send lands a moment after the open, still inside the entry fill.
    act(() => { vi.advanceTimersByTime(500) })
    act(() => { t.view.result.current.scrollToBottom('smooth') })
    act(() => { vi.advanceTimersByTime(20) }) // the frame the glide starts in
    expect(smooth.length).toBeGreaterThan(0)
    // Partway through the glide, a row above settles and the content reprices.
    t.state.scrollTop += 300
    const midGlide = settleRowAbove(t)
    expect(t.state.scrollTop).toBe(midGlide)
  })

  it('keeps following when a session is opened from another one with different chrome above its rows', () => {
    const t = openAtBottom('entry-fill-pin-from')
    const props = { getKey, externalScrollerRef: { current: t.el }, followOutput: true, runActive: false }
    // The chrome above the rows: an earlier-messages bar in the first session
    // (110 px), a shorter band in the one opened next (64 px).
    let lead = 110
    const sentinel = document.createElement('div')
    sentinel.getBoundingClientRect = () =>
      ({ top: lead - t.state.scrollTop, bottom: lead - t.state.scrollTop, left: 0, right: 390, width: 390, height: 0, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    ;(t.view.result.current.topSentinelRef as { current: HTMLDivElement | null }).current = sentinel
    document.body.appendChild(t.el)
    onTestFinished(() => t.el.remove())
    // The reader stays on it past the entry fill.
    act(() => { vi.advanceTimersByTime(ENTRY_FILL_MAX_MS + 1) })
    act(() => { t.view.rerender({ ...props, items: mkItems(30), sessionId: 'entry-fill-pin-from' }) })
    act(() => { vi.advanceTimersByTime(200) })
    // The reader opens the other session, whose cached tail is already longer.
    lead = 64
    t.state.scrollHeight = 9000
    act(() => { t.view.rerender({ ...props, items: mkItems(60), sessionId: 'entry-fill-pin-to' }) })
    expect(t.state.scrollTop).toBe(9000 - VIEW)
    // The landing's own frames run; a row of the tail then settles.
    act(() => { vi.advanceTimersByTime(80) })
    settleRowAbove(t, 50)
    expect(t.state.scrollTop).toBe(t.state.scrollHeight - VIEW)
    expect(t.view.result.current.getFollow()).toBe(true)
  })

  const inputs: Array<[string, (el: HTMLElement) => void]> = [
    ['a wheel', (el) => el.dispatchEvent(new WheelEvent('wheel', { deltaY: -120 }))],
    ['a touch drag', (el) => {
      el.dispatchEvent(Object.assign(new Event('touchstart'), { touches: [{ clientY: 100 }] }))
      el.dispatchEvent(Object.assign(new Event('touchmove'), { touches: [{ clientY: 160 }] }))
    }],
    ['a scrolling key', (el) => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp' }))],
    ['a scrollbar grab', (el) => el.dispatchEvent(Object.assign(new Event('pointerdown'), { clientX: 385, clientY: 100 }))],
  ]
  it.each(inputs)('after %s the rule is off: the reader stays where the move put them', (_name, input) => {
    const t = openAtBottom(`entry-fill-pin-${_name.replace(/\W+/g, '-')}`)
    act(() => { input(t.el) })
    // Past the gesture-settle window, so the input's own hold has ended and
    // only the entry-fill rule could still carry the reader.
    act(() => { vi.advanceTimersByTime(200) })
    const moved = settleRowAbove(t)
    expect(t.state.scrollTop).toBe(moved)
    expect(t.view.result.current.getFollow()).toBe(false)
  })
})
