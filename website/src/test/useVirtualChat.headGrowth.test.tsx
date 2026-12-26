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
 * Driven through the real hook and its ResizeObserver, like
 * `useVirtualChat.midStreamReader`, so the test fails if the measurement stops
 * telling a head growth from a growth at the bottom.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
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

describe('useVirtualChat: an older page that grows the top row at its head holds the reader', () => {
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

  /** Two rows at the very top, the first one's top under a 40px bar. */
  function setup() {
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 1000, clientHeight: 600 })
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
      state.scrollTop = 0
      el.dispatchEvent(new Event('scroll'))
    })
    const top = { top: 40, h: 300 }
    const topRow = makeRow(top)
    const next = makeRow({ top: 340, h: 400 })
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
})

/**
 * The top-down layout (`followEdge: 'top'`): turns are drawn newest first and
 * older history pages in at the BOTTOM, so the turn whose opening message is
 * still unloaded is the LAST row. An older page can land into its head there,
 * below every newer row. The head credit is the reader's row's own reprice
 * (`measureResizeEntries` classifies only the anchor row), so it must hold a
 * reader on that row and leave a reader on a newer row above it alone.
 */
describe('useVirtualChat: top-down, an older page that grows the last row at its head', () => {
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

  /** A newer turn, then the headless oldest one, with the reader released at
   *  `scrollTop`. `dockBand` is the top band the composer dock covers: the
   *  shell pays it as the scroller's top padding and marks the layout with a
   *  `[data-vc-leading]` child (TranscriptScrollShell). */
  function setup(scrollTop: number, newer: { top: number; h: number }, oldest: { top: number; h: number }, dockBand = 0) {
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 1000, clientHeight: 600 })
    if (dockBand > 0) {
      el.style.paddingTop = `${dockBand}px`
      el.appendChild(document.createElement('div')).setAttribute('data-vc-leading', '')
      // Attached, as the page's scroller is: a detached element has no
      // computed style, so its padding would read as 0.
      document.body.appendChild(el)
      onTestFinished(() => { el.remove() })
    }
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const items: Row[] = [
      { key: 'row-u4', lead: 'u4', tail: 'a5' },
      { key: 'hlt-r3', lead: 'r2', tail: 'r3' },
    ]
    const props = { sessionId: 'head-growth-top', getKey, getStableId, getAltId, externalScrollerRef: ref, followOutput: true, followEdge: 'top' as const }
    const view = renderHook((p: UseVirtualChatOptions<Row>) => useVirtualChat<Row>(p), { initialProps: { items, ...props } })
    // The reader scrolled down, away from the live edge at 0: follow is released.
    act(() => {
      state.scrollTop = scrollTop
      el.dispatchEvent(new Event('scroll'))
    })
    const oldestRow = makeRow(oldest)
    act(() => {
      view.result.current.measureRef(0)(makeRow(newer))
      view.result.current.measureRef(1)(oldestRow)
    })
    const rerender = (rows: Row[]) => view.rerender({ items: rows, ...props })
    return { state, rerender, items, oldestRow }
  }

  it('holds a reader on the oldest row: scrollTop moves by the growth', () => {
    // At the bottom, reading the oldest turn: the newer row ends at the
    // viewport's top and the oldest row's top is on it, so the straddling
    // rule credits none of the growth (the bottom layout's top-row case).
    const oldest = { top: 0, h: 600 }
    const { state, rerender, items, oldestRow } = setup(400, { top: -350, h: 350 }, oldest)
    rerender([items[0], { ...items[1], lead: 'r0' }])
    oldest.h += 252
    state.scrollHeight += 252
    act(() => { fire?.([{ target: oldestRow }]) })
    expect(state.scrollTop).toBe(400 + 252)
  })

  it('holds a reader on the oldest row when the newer row ends under the composer dock', () => {
    // The dock covers the top 216px. The newer row ends at 200, under the
    // glass, so the oldest row is the first one the reader can read, from
    // 216 down: it is the reader's row, not the newer one.
    const oldest = { top: 200, h: 600 }
    const { state, rerender, items, oldestRow } = setup(400, { top: -100, h: 300 }, oldest, 216)
    rerender([items[0], { ...items[1], lead: 'r0' }])
    oldest.h += 252
    state.scrollHeight += 252
    act(() => { fire?.([{ target: oldestRow }]) })
    expect(state.scrollTop).toBe(400 + 252)
  })

  it('leaves a reader on a newer row above it where they are', () => {
    // Reading the newer turn at the viewport's top; the oldest row is on screen below it.
    const oldest = { top: 380, h: 300 }
    const { state, rerender, items, oldestRow } = setup(200, { top: -120, h: 500 }, oldest)
    rerender([items[0], { ...items[1], lead: 'r0' }])
    oldest.h += 252
    state.scrollHeight += 252
    act(() => { fire?.([{ target: oldestRow }]) })
    expect(state.scrollTop).toBe(200)
  })
})
