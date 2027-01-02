/**
 * A Bot chat whose older page lands INTO the top row, with the reader at the
 * very top of the transcript.
 *
 * A Bot's chat hides its tool, wake and retry rows, so an older page of 100 rows
 * can hold only replies that belong to the turn already at the top of the list
 * (its opening message is still further back). The page then adds no row: the
 * top row keeps its key and grows at its HEAD. At scrollTop 0 that row's top is
 * inside the viewport, so the straddling rule credits none of the growth, and
 * Chromium's native scroll anchoring does nothing at offset 0. The reader's text
 * moved down by the whole page, the "load earlier" bar was on screen again, and
 * the walk fetched one more page.
 *
 * A row can also grow at its TAIL: a turn that the foot of a window of old rows cuts takes
 * the messages of the next page, and a running turn its next step. What the row already drew
 * stays where it is, so the reader must not be moved, though the row crosses the top
 * edge of the screen and grows as if its text had wrapped anew.
 *
 * Driven through the real hook and its ResizeObserver, like
 * `useVirtualChat.midStreamReader`, so the test fails if the measurement stops
 * telling a head growth from a growth at the bottom.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import type { RefObject } from 'react'
import { useVirtualChat, type UseVirtualChatOptions } from '../hooks/virtualizer/useVirtualChat'

interface Geom { scrollTop: number; scrollHeight: number; clientHeight: number }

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
  ;(el as unknown as { scrollTo: (o: { top: number }) => void }).scrollTo = (o) => { state.scrollTop = o.top }
  el.getBoundingClientRect = () =>
    ({ top: 0, bottom: 600, left: 0, right: 390, width: 390, height: 600, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
  return { el, state }
}

function makeRow(box: { top: number; h: number }) {
  const node = document.createElement('div')
  Object.defineProperty(node, 'offsetHeight', { configurable: true, get: () => box.h })
  node.getBoundingClientRect = () =>
    ({
      top: box.top, bottom: box.top + box.h, left: 0, right: 390,
      width: 390, height: box.h, x: 0, y: box.top, toJSON: () => ({}),
    }) as DOMRect
  return node
}

/** A display row: its key, and the first and last message it draws. */
interface Row { key: string; lead: string; tail: string }
const getKey = (it: Row) => it.key
const getStableId = (it: Row) => `a-${it.tail}`
const getAltId = (it: Row) => `l-${it.lead}`

describe('useVirtualChat: a page that grows a row holds the reader', () => {
  let origRaf: typeof requestAnimationFrame
  let origRO: typeof ResizeObserver | undefined
  let fire: ((entries: { target: Element }[]) => void) | undefined

  beforeEach(() => {
    localStorage.clear()
    origRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { cb(0); return 0 }) as typeof requestAnimationFrame
    origRO = globalThis.ResizeObserver
    globalThis.ResizeObserver = class {
      constructor(cb: ResizeObserverCallback) {
        fire = (entries) => cb(entries as unknown as ResizeObserverEntry[], this as unknown as ResizeObserver)
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
    globalThis.requestAnimationFrame = origRaf
    if (origRO) globalThis.ResizeObserver = origRO
    fire = undefined
  })

  /** Two rows at the very top, the first one's top under a 40px bar; or, with the
   *  reader at `at`, as far up as that takes them. */
  function setup(at = 0, height = 300) {
    const { el, state } = makeScroller({ scrollTop: at, scrollHeight: 700 + height, clientHeight: 600 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const items: Row[] = [
      { key: 'hlt-r3', lead: 'r2', tail: 'r3' },
      { key: 'row-u4', lead: 'u4', tail: 'a5' },
    ]
    const view = renderHook(
      (props: UseVirtualChatOptions<Row>) => useVirtualChat<Row>(props),
      {
        initialProps: {
          items, sessionId: 'head-growth', getKey, getStableId, getAltId, externalScrollerRef: ref, followOutput: true,
        },
      },
    )
    // The reader climbed to the top: follow is released.
    act(() => {
      state.scrollTop = at
      el.dispatchEvent(new Event('scroll'))
    })
    const top = { top: 40 - at, h: height }
    const topRow = makeRow(top)
    const next = makeRow({ top: 40 - at + height, h: 400 })
    act(() => {
      view.result.current.measureRef(0)(topRow)
      view.result.current.measureRef(1)(next)
    })
    const rerender = (rows: Row[]) => view.rerender({ items: rows, sessionId: 'head-growth', getKey, getStableId, getAltId, externalScrollerRef: ref, followOutput: true })
    return { state, rerender, items, top, topRow }
  }

  it('moves scrollTop by the growth when the page lands in the top row', () => {
    const { state, rerender, items, top, topRow } = setup()
    // The page: two earlier replies join the top row ahead of r2. Same key and
    // same tail, a new lead, and 252px more height at the head.
    const landed: Row[] = [{ ...items[0], lead: 'r0' }, items[1]]
    rerender(landed)
    top.h += 252
    state.scrollHeight += 252
    act(() => { fire?.([{ target: topRow }]) })
    // Pre-fix: 0. The reader's text moved down by the whole page.
    expect(state.scrollTop).toBe(252)
  })

  it('keeps the half pixel whole-pixel scrollTop drops, so two landings do not drift', () => {
    // The engine keeps scrollTop in whole pixels and rounds a half up, while
    // rows are laid out in fractions. Each 100.5px landing then missed by half
    // a pixel the same way, and the reader's text crept up a pixel per two.
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 1000, clientHeight: 600 })
    Object.defineProperty(el, 'scrollTop', {
      configurable: true,
      get: () => state.scrollTop,
      set: (v: number) => { state.scrollTop = Math.round(v) },
    })
    ;(el as unknown as { scrollTo: (o: { top: number }) => void }).scrollTo = (o) => { state.scrollTop = Math.round(o.top) }
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const props = (rows: Row[]) => ({ items: rows, sessionId: 'head-growth-round', getKey, getStableId, getAltId, externalScrollerRef: ref, followOutput: true })
    let rows: Row[] = [
      { key: 'hlt-r3', lead: 'r2', tail: 'r3' },
      { key: 'row-u4', lead: 'u4', tail: 'a5' },
    ]
    const view = renderHook((p: UseVirtualChatOptions<Row>) => useVirtualChat<Row>(p), { initialProps: props(rows) })
    // The reader climbed to the top: follow is released.
    act(() => { state.scrollTop = 0; el.dispatchEvent(new Event('scroll')) })
    // Rows move with scrollTop, as on screen.
    const box = { h: 300, get top() { return 40 - state.scrollTop } }
    const topRow = makeRow(box)
    act(() => { view.result.current.measureRef(0)(topRow) })
    for (const lead of ['r1', 'r0']) {
      rows = [{ ...rows[0], lead }, rows[1]]
      view.rerender(props(rows))
      box.h += 100.5
      state.scrollHeight += 100.5
      act(() => { fire?.([{ target: topRow }]) })
      // The write raises a scroll event, which re-reads where the rows are.
      act(() => { el.dispatchEvent(new Event('scroll')) })
    }
    // 201px landed above the reader's text: scrollTop holds it exactly.
    expect(state.scrollTop).toBe(201)
  })

  it('carries no part of a write the scroller clamped at its bound', () => {
    // At scrollTop 0 a correction of -100px is clamped to 0. That 100px is no
    // reachable place, so the next landing must not be short by it.
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 1000, clientHeight: 600 })
    Object.defineProperty(el, 'scrollTop', {
      configurable: true,
      get: () => state.scrollTop,
      set: (v: number) => { state.scrollTop = Math.max(0, Math.round(v)) },
    })
    ;(el as unknown as { scrollTo: (o: { top: number }) => void }).scrollTo = (o) => { state.scrollTop = Math.max(0, Math.round(o.top)) }
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const props = (rows: Row[]) => ({ items: rows, sessionId: 'head-growth-clamp', getKey, getStableId, getAltId, externalScrollerRef: ref, followOutput: true })
    let rows: Row[] = [
      { key: 'hlt-r3', lead: 'r2', tail: 'r3' },
      { key: 'row-u4', lead: 'u4', tail: 'a5' },
    ]
    const view = renderHook((p: UseVirtualChatOptions<Row>) => useVirtualChat<Row>(p), { initialProps: props(rows) })
    act(() => { state.scrollTop = 0; el.dispatchEvent(new Event('scroll')) })
    const box = { h: 300, get top() { return 40 - state.scrollTop } }
    const topRow = makeRow(box)
    act(() => { view.result.current.measureRef(0)(topRow) })
    for (const [lead, dh] of [['r1', -100], ['r0', 252]] as const) {
      rows = [{ ...rows[0], lead }, rows[1]]
      view.rerender(props(rows))
      box.h += dh
      state.scrollHeight += dh
      act(() => { fire?.([{ target: topRow }]) })
      act(() => { el.dispatchEvent(new Event('scroll')) })
    }
    expect(state.scrollTop).toBe(252)
  })

  it('DISCRIMINATOR: the same row growing with its lead unchanged (at its bottom) moves nothing', () => {
    const { state, rerender, items, top, topRow } = setup()
    rerender([{ ...items[0] }, items[1]])
    top.h += 252
    state.scrollHeight += 252
    act(() => { fire?.([{ target: topRow }]) })
    expect(state.scrollTop).toBe(0)
  })

  // The reader is 500px into a row of 900px. `ends` are the messages that changed at the
  // ends of the row, and `later` is one more change: after how long, and by how much.
  it.each<[string, Partial<Row>, number, [number, number] | null, number]>([
    ['moves nothing when the messages of the next page land in the row', { tail: 'r9' }, 252, null, 500],
    ['moves nothing while those messages take their final height', { tail: 'r9' }, 252, [100, 60], 500],
    ['holds the reader against a later change, which can be anywhere in the row', { tail: 'r9' }, 252, [1000, 60], 560],
    ['holds the reader when the row folds its earlier steps at that moment', { tail: 'r9' }, -120, null, 380],
    ['holds the reader when a page landed at each end: how much of it is above is not known', { lead: 'r0', tail: 'r9' }, 252, null, 752],
    ['DISCRIMINATOR: the same growth with both ends unchanged is a reprice, and is paid', {}, 252, null, 752],
  ])('at its tail: %s', (_name, ends, grows, later, scrollTop) => {
    const { state, rerender, items, top, topRow } = setup(500, 900)
    const resize = (by: number) => {
      top.h += by
      state.scrollHeight += by
      act(() => { fire?.([{ target: topRow }]) })
    }
    rerender([{ ...items[0], ...ends }, items[1]])
    resize(grows)
    if (later) {
      act(() => { vi.advanceTimersByTime(later[0]) })
      resize(later[1])
    }
    expect(state.scrollTop).toBe(scrollTop)
  })
})
