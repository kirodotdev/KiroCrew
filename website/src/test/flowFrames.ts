/**
 * A small browser for a scrolled column of blocks, under happy-dom, which lays nothing
 * out and paints nothing. A test can ask what a reader would: which rows are on screen,
 * and did they move.
 *
 * The scroller is the element of class `chat-container`, and `heightOf` gives each of
 * its children a height. The scroll range and the place of every block follow from that,
 * as in a browser that does not anchor scrolling by itself. An element inside a block
 * has the box of its block, and a block that the page does not lay out has no box.
 *
 * One `frame()` is what a browser does before it paints: the `scroll` events of the
 * scrollers that moved, the animation frames, and then the observers of boxes that
 * changed their size or came into reach. The test fakes the clock first
 * (`vi.useFakeTimers`), so that timers, the clock and the frames move together. Frame
 * ids are never reused.
 */
import { act } from '@testing-library/react'
import { vi } from 'vitest'

interface FlowOptions {
  height: number
  /** A page that measures its rows per width records none without one. */
  width: number
  /** The height of one child of the scroller, and of a row in the measure farm. */
  heightOf: (block: HTMLElement) => number
}

export type FlowFrames = ReturnType<typeof installFlowFrames>

const isScroller = (el: Element | null): el is HTMLElement => !!el?.classList.contains('chat-container')
/** The child of the scroller that `el` is, or is in. */
const blockOf = (el: HTMLElement | null): HTMLElement | null => (!el || isScroller(el.parentElement) ? el : blockOf(el.parentElement))
/** False for an element that CSS takes out of the layout: `hidden`, and Tailwind's
 *  `empty:hidden` while it has no content. */
const hasBox = (el: HTMLElement) => !el.hidden && !(el.classList.contains('empty:hidden') && !el.hasChildNodes())

export function installFlowFrames({ height, width, heightOf: drawn }: FlowOptions) {
  const heightOf = (block: Element) => (hasBox(block as HTMLElement) ? drawn(block as HTMLElement) : 0)
  const heights = (blocks: Element[]) => blocks.reduce((sum, block) => sum + heightOf(block), 0)
  const rect = (top: number, h: number, w: number) =>
    ({ top, bottom: top + h, height: h, left: 0, right: w, width: w, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

  const tops = new WeakMap<Element, number>()
  const moved = new Set<Element>()
  /** Where `el` is once it is asked to go to `top`. A column that became shorter stays
   *  where that put it. */
  const scroll = (el: HTMLElement, top = tops.get(el) ?? 0) => {
    const to = isScroller(el) ? Math.max(0, Math.min(top, heights([...el.children]) - height)) : top
    if (to !== (tops.get(el) ?? 0)) {
      tops.set(el, to)
      if (isScroller(el)) moved.add(el)
    }
    return to
  }

  const proto = HTMLElement.prototype as unknown as Record<string, unknown>
  const saved = new Map<string, PropertyDescriptor | undefined>()
  const define = (name: string, descriptor: PropertyDescriptor & ThisType<HTMLElement>) => {
    saved.set(name, Object.getOwnPropertyDescriptor(proto, name))
    Object.defineProperty(proto, name, { configurable: true, ...descriptor })
  }
  define('clientHeight', { get() { return isScroller(this) ? height : 0 } })
  define('clientWidth', { get() { return isScroller(this) ? width : 0 } })
  define('scrollHeight', { get() { return isScroller(this) ? Math.max(height, heights([...this.children])) : 0 } })
  define('scrollTop', { get() { return scroll(this) }, set(top: number) { scroll(this, top) } })
  define('scrollTo', { writable: true, value(to: { top?: number }) { scroll(this, to.top) } })
  define('offsetHeight', { get() { return isScroller(this.parentElement) || this.hasAttribute('data-farm-index') ? heightOf(this) : 0 } })
  define('offsetWidth', { get() { return this.getBoundingClientRect().width } })
  define('getBoundingClientRect', {
    writable: true,
    value() {
      if (isScroller(this)) return rect(0, height, width)
      const block = blockOf(this)
      if (!block || !hasBox(block)) return rect(0, 0, 0)
      const column = block.parentElement!
      const blocks = [...column.children]
      return rect(heights(blocks.slice(0, blocks.indexOf(block))) - scroll(column), heightOf(block), width)
    },
  })

  const observers = new Set<() => void>()
  /** One kind of observer: it tells each box of which `see` differs from the last time. */
  const observer = (unseen: unknown, see: (box: DOMRect, root: Element | null, margin: number) => unknown, entry: (box: DOMRect, seen: unknown) => object) => class {
    told = new Map<Element, unknown>()
    constructor(cb: (entries: object[], self: object) => void, { root = null, rootMargin = '0' }: IntersectionObserverInit = {}) {
      observers.add(() => {
        const entries = [...this.told].flatMap(([target, was]) => {
          const box = target.getBoundingClientRect()
          const now = see(box, root as Element | null, Number.parseFloat(rootMargin))
          this.told.set(target, now)
          return now === was ? [] : [{ target, ...entry(box, now) }]
        })
        if (entries.length) cb(entries, this)
      })
    }
    observe(el: Element) { if (!this.told.has(el)) this.told.set(el, unseen) }
    unobserve(el: Element) { this.told.delete(el) }
    disconnect() { this.told.clear() }
    takeRecords() { return [] }
  }
  // A block of no height is told once, for its width, and one without a box never.
  vi.stubGlobal('ResizeObserver', observer('0,0', box => [box.width, box.height].join(), contentRect => ({ contentRect })))
  // A box watched against the whole page counts as in view.
  vi.stubGlobal('IntersectionObserver', observer(null, (box, root, margin) => {
    const view = root?.getBoundingClientRect()
    return !view || (box.bottom >= view.top - margin && box.top <= view.bottom + margin)
  }, (_box, isIntersecting) => ({ isIntersecting })))

  let queue = new Map<number, FrameRequestCallback>()
  let lastId = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { queue.set(++lastId, cb); return lastId })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { queue.delete(id) })

  /** The observers alone, for what changes again before the next frame. */
  const observe = () => act(() => { for (const tell of observers) tell() })
  return {
    observe,
    /** Paint once, `ms` after the last time. */
    frame(ms = 16) {
      act(() => {
        vi.advanceTimersByTime(ms)
        const scrolled = [...moved]
        moved.clear()
        for (const el of scrolled) el.dispatchEvent(new Event('scroll'))
        const due = queue
        queue = new Map()
        for (const cb of due.values()) cb(performance.now())
      })
      observe()
    },
    undo() {
      for (const [name, was] of saved) {
        if (was) Object.defineProperty(proto, name, was)
        else delete proto[name]
      }
      vi.unstubAllGlobals()
    },
  }
}
