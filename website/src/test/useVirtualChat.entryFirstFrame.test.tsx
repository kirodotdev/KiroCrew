/**
 * Feature: chat-virtualizer -- the first frame of an opened session covers the
 * viewport.
 *
 * A session that opens at the bottom lands its page in one bulk growth, and the
 * follow owner mounts the tail window (overscan + 1 rows) for it. Rows shorter
 * than that window's share of the viewport leave the top of the viewport on the
 * spacer. The recompute that widens the window was a passive effect, and an
 * update from a passive effect renders in a later task, which a browser often
 * runs after it has painted the frame: in Chromium, 7-8 of 10 cold opens of a
 * chat of one-line messages showed 104 px of spacer above the first row for a
 * frame.
 *
 * "The first frame" here is the DOM once the task that lands the page has done
 * its synchronous work: the landing renders inside flushSync, and an update
 * React defers to a later task stays queued until the act scope ends.
 *
 * Layout is the deterministic engine of the entry-stages suite, with rows
 * SHORTER than the estimate, and the chat page's eager first measurement.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render as rtlRender, act } from '@testing-library/react'
import { flushSync } from 'react-dom'
import { type RefObject } from 'react'

import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'
import { LANDING_LEADING_STEPS } from '../hooks/virtualizer/windowRange'

interface Item { id: string }
const getKey = (it: Item) => it.id
const mkItems = (n: number): Item[] => Array.from({ length: n }, (_, i) => ({ id: `m${i}` }))

/** Every row's laid-out height (a test can set it; reset after each). */
let rowH = 40
const ESTIMATE = 100
const OVERSCAN = 6
const CLIENT = 500
const ROWS = 100

function rect(top: number, height: number): DOMRect {
  return {
    top, bottom: top + height, height, left: 0, right: 0, width: 0, x: 0, y: top,
    toJSON() { return {} },
  } as DOMRect
}

function Harness({ items, scrollerRef }: { items: Item[]; scrollerRef: RefObject<HTMLDivElement | null> }) {
  const v = useVirtualChat<Item>({
    items, sessionId: 'entry-first-frame', getKey, overscan: OVERSCAN,
    externalScrollerRef: scrollerRef, estimatedHeight: ESTIMATE, eagerFirstMeasure: true,
  })
  return (
    <div ref={scrollerRef as RefObject<HTMLDivElement>} data-scroller>
      <div ref={v.topSentinelRef} data-sentinel="top" />
      <div data-spacer="before" style={{ height: v.offsetBefore }} />
      {v.virtualItems.map((it) => (
        <div key={it.key} data-index={it.index} data-key={it.key} ref={v.measureRef(it.index)} />
      ))}
      <div data-spacer="after" style={{ height: v.offsetAfter }} />
      <div ref={v.bottomSentinelRef} data-sentinel="bottom" />
    </div>
  )
}

const mountedIndexes = (el: HTMLElement): number[] =>
  Array.from(el.querySelectorAll('[data-index]')).map((n) => Number((n as HTMLElement).getAttribute('data-index')))

describe('useVirtualChat: the first frame of an opened session covers the viewport', () => {
  let restore: (() => void) | null = null
  let origRaf: typeof requestAnimationFrame
  let origCaf: typeof cancelAnimationFrame
  let origIO: typeof IntersectionObserver
  let origRO: typeof ResizeObserver

  const childHeight = (child: Element): number => {
    const di = (child as HTMLElement).getAttribute('data-index')
    if (di !== null) return rowH
    const h = (child as HTMLElement).style?.height
    return h ? parseFloat(h) : 0
  }
  const contentHeight = (scroller: HTMLElement) =>
    Array.from(scroller.children).reduce((s, c) => s + childHeight(c), 0)

  function installFakeLayout(scroller: HTMLElement) {
    const proto = HTMLElement.prototype
    const origRect = proto.getBoundingClientRect
    const origOffsetH = Object.getOwnPropertyDescriptor(proto, 'offsetHeight')
    proto.getBoundingClientRect = function (this: HTMLElement): DOMRect {
      if (this === scroller) return rect(0, CLIENT)
      if (this.parentElement === scroller) {
        let y = 0
        for (const sib of Array.from(scroller.children)) {
          if (sib === this) break
          y += childHeight(sib)
        }
        return rect(y - scroller.scrollTop, childHeight(this))
      }
      return origRect.call(this)
    }
    Object.defineProperty(proto, 'offsetHeight', {
      configurable: true,
      get(this: HTMLElement) { return this.getAttribute('data-index') !== null ? rowH : 0 },
    })
    restore = () => {
      proto.getBoundingClientRect = origRect
      if (origOffsetH) Object.defineProperty(proto, 'offsetHeight', origOffsetH)
      else delete (proto as unknown as Record<string, unknown>).offsetHeight
    }
  }

  beforeEach(() => {
    localStorage.clear()
    origRaf = globalThis.requestAnimationFrame
    origCaf = globalThis.cancelAnimationFrame
    // Frames never run here: everything under test happens before the first one.
    globalThis.requestAnimationFrame = (() => 1) as unknown as typeof requestAnimationFrame
    globalThis.cancelAnimationFrame = (() => {}) as typeof cancelAnimationFrame
    class FakeObserver {
      constructor(readonly cb: unknown) {}
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() { return [] }
      root: Element | null = null
      rootMargin = ''
      thresholds: number[] = []
    }
    origIO = globalThis.IntersectionObserver
    globalThis.IntersectionObserver = FakeObserver as unknown as typeof IntersectionObserver
    origRO = globalThis.ResizeObserver
    globalThis.ResizeObserver = FakeObserver as unknown as typeof ResizeObserver
  })

  afterEach(() => {
    rowH = 40
    restore?.()
    restore = null
    globalThis.requestAnimationFrame = origRaf
    globalThis.cancelAnimationFrame = origCaf
    globalThis.IntersectionObserver = origIO
    globalThis.ResizeObserver = origRO
  })

  /** Viewport pixels not covered by any mounted row. */
  const blankPx = (el: HTMLElement): number => {
    const spans = Array.from(el.querySelectorAll('[data-index]'))
      .map((n) => (n as HTMLElement).getBoundingClientRect())
      .map((r) => [Math.max(0, r.top), Math.min(CLIENT, r.bottom)] as const)
      .filter(([a, b]) => b > a)
      .sort((x, y) => x[0] - y[0])
    let covered = 0
    let at = 0
    for (const [a, b] of spans) {
      if (b <= at) continue
      covered += b - Math.max(a, at)
      at = b
    }
    return Math.round(CLIENT - covered)
  }

  /** Mount empty (a session whose page is still loading), then land its page
   *  and read the DOM the landing task leaves for the browser to paint.
   *  `afterDeferred` is the blank once the work React deferred has run too. */
  function openSession() {
    const scrollerRef: RefObject<HTMLDivElement | null> = { current: null }
    let scrollTop = 0
    const view = rtlRender(<Harness items={[]} scrollerRef={scrollerRef} />)
    const el = scrollerRef.current!
    // A browser clamps scrollTop to the content that is there when it is read.
    const maxTop = () => Math.max(0, contentHeight(el) - CLIENT)
    Object.defineProperty(el, 'scrollTop', {
      configurable: true,
      get: () => Math.min(scrollTop, maxTop()),
      set: (v: number) => { scrollTop = Math.max(0, Math.min(v, maxTop())) },
    })
    Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => CLIENT })
    Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => contentHeight(el) })
    installFakeLayout(el)
    let firstFrame = { blank: -1, mounted: [] as number[], tailGap: -1 }
    act(() => {
      flushSync(() => { view.rerender(<Harness items={mkItems(ROWS)} scrollerRef={scrollerRef} />) })
      const last = el.querySelector(`[data-index="${ROWS - 1}"]`) as HTMLElement | null
      firstFrame = {
        blank: blankPx(el),
        mounted: mountedIndexes(el),
        tailGap: last ? Math.abs(last.getBoundingClientRect().bottom - CLIENT) : Infinity,
      }
    })
    return { ...firstFrame, afterDeferred: blankPx(el) }
  }

  it('shows rows, not spacer, across the whole viewport in the frame that opens the session', () => {
    // The tail window alone is overscan + 1 rows: 7 x 40 px of a 500 px viewport.
    expect((OVERSCAN + 1) * rowH).toBeLessThan(CLIENT)
    const frame = openSession()
    expect(frame.blank, 'blank px in the first frame').toBe(0)
    expect(frame.mounted).toContain(ROWS - 1)
    expect(frame.tailGap, 'last row at the viewport bottom').toBeLessThan(1)
  })

  it('still mounts only the first stage of the overscan in that frame', () => {
    // Covering the viewport must not bring the rows above it into the open task.
    const frame = openSession()
    const visible = Math.ceil(CLIENT / rowH)
    const firstShown = ROWS - visible
    const above = frame.mounted.filter((i) => i < firstShown)
    expect(above.length).toBeLessThanOrEqual(LANDING_LEADING_STEPS[0])
  })

  it('keeps those rows mounted once the work deferred past that frame has run', () => {
    // Rows a fifth of the estimate: the passive recompute the landing scheduled
    // reads the estimate, and wants a window far shorter than the one the
    // first frame mounted at the rows' real heights.
    rowH = 20
    const frame = openSession()
    expect(frame.blank, 'blank px in the first frame').toBe(0)
    expect(frame.afterDeferred, 'blank px after the deferred work').toBe(0)
  })
})
