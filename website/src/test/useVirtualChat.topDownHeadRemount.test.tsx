/**
 * The top-down layout (`followEdge: 'top'`): turns are drawn newest first, so
 * older history pages in at the END of the list. The oldest loaded turn is
 * headless (its opening prompt is still unloaded) and is keyed by its last
 * message, `hlt-<tail>` (rowKeys.ts). When a page brings that prompt, the key
 * flips to the lead's in place and React remounts the row, now taller at its
 * head by the prompt. A reader released on that row is reading its replies,
 * which now sit lower by the prompt's height, so scrollTop must grow by it.
 *
 * Index 0 (the newest turn) holds across the landing, so the bottom layout's
 * index-0 captures do not see it, and the remounted node has no earlier
 * height for the resize pass. These tests render real rows, so React remounts
 * the node and attaches its ref in the commit, as the host does, with the
 * host's `eagerFirstMeasure`.
 *
 * jsdom has no layout. getBoundingClientRect walks the scroller's children,
 * summing heights minus scrollTop, the engine `useVirtualChat.prependAnchor`
 * uses.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render as rtlRender, act } from '@testing-library/react'
import { type RefObject } from 'react'

import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'

/** A display row: its key, and the first and last message it draws. */
interface Row { id: string; lead: string; tail: string }

const CLIENT = 400
/** Rendered height per row key. */
let heightByKey: Record<string, number> = {}

function rect(top: number, height: number): DOMRect {
  return {
    top, bottom: top + height, height, left: 0, right: 0, width: 0, x: 0, y: top,
    toJSON() { return {} },
  } as DOMRect
}

function heightOf(node: HTMLElement): number {
  const key = node.getAttribute('data-key')
  if (key !== null) return heightByKey[key] ?? 100
  const h = node.style?.height
  return h ? parseFloat(h) : 0
}

describe('useVirtualChat: top-down, an older page that remounts the oldest row with its prompt', () => {
  let restore: (() => void) | null = null
  let origRaf: typeof requestAnimationFrame
  let origIO: typeof IntersectionObserver
  let frames: FrameRequestCallback[] = []
  const flush = () => act(() => { const f = frames; frames = []; f.forEach((cb) => cb(0)) })

  beforeEach(() => {
    localStorage.clear()
    frames = []
    heightByKey = {}
    origRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => {
      frames.push(cb)
      return frames.length
    }) as typeof requestAnimationFrame
    class FakeIO {
      constructor(readonly cb: IntersectionObserverCallback) {}
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() { return [] }
      root: Element | null = null
      rootMargin = ''
      thresholds: number[] = []
    }
    origIO = globalThis.IntersectionObserver
    globalThis.IntersectionObserver = FakeIO as unknown as typeof IntersectionObserver
  })

  afterEach(() => {
    restore?.()
    restore = null
    globalThis.requestAnimationFrame = origRaf
    globalThis.IntersectionObserver = origIO
  })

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
          y += heightOf(sib as HTMLElement)
        }
        return rect(y - scroller.scrollTop, heightOf(this))
      }
      return origRect.call(this)
    }
    Object.defineProperty(proto, 'offsetHeight', {
      configurable: true,
      get(this: HTMLElement) { return this.getAttribute('data-key') !== null ? heightOf(this) : 0 },
    })
    restore = () => {
      proto.getBoundingClientRect = origRect
      if (origOffsetH) Object.defineProperty(proto, 'offsetHeight', origOffsetH)
      else delete (proto as unknown as Record<string, unknown>).offsetHeight
    }
  }

  /** Two newer turns, then the headless oldest one (800px), with the reader
   *  released at `scrollTop`. */
  function mount(scrollTop: number) {
    const scrollerRef: RefObject<HTMLDivElement | null> = { current: null }
    let top = 0
    function TopDownHarness({ items }: { items: Row[] }) {
      const v = useVirtualChat<Row>({
        items, sessionId: 'top-down-remount', overscan: 2, externalScrollerRef: scrollerRef,
        getKey: (it) => it.id, getStableId: (it) => `a-${it.tail}`, getAltId: (it) => `l-${it.lead}`,
        followOutput: true, followEdge: 'top', eagerFirstMeasure: true,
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
    const items: Row[] = [
      { id: 'row-u8', lead: 'u8', tail: 'a9' },
      { id: 'row-u6', lead: 'u6', tail: 'a7' },
      { id: 'hlt-a3', lead: 'a1', tail: 'a3' },
    ]
    heightByKey = { 'hlt-a3': 800 }
    const view = rtlRender(<TopDownHarness items={items} />)
    const el = scrollerRef.current!
    Object.defineProperty(el, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => CLIENT })
    Object.defineProperty(el, 'scrollHeight', {
      configurable: true,
      get: () => Array.from(el.children).reduce((h, c) => h + heightOf(c as HTMLElement), 0),
    })
    installFakeLayout(el)
    flush()
    // The reader scrolled down, away from the live edge at 0: follow is released.
    act(() => { top = scrollTop; el.dispatchEvent(new Event('scroll')) })
    flush()
    const land = (rows: Row[]) => {
      act(() => { view.rerender(<TopDownHarness items={rows} />) })
      flush()
    }
    return { el, items, land, scrollTop: () => top }
  }

  function screenBox(el: HTMLElement, key: string): { top: number; bottom: number } | null {
    const node = el.querySelector(`[data-key="${key}"]`) as HTMLElement | null
    if (!node) return null
    const r = node.getBoundingClientRect()
    return { top: r.top, bottom: r.bottom }
  }

  it('holds a reader on the oldest row when its prompt lands and the count holds', () => {
    // The newer rows end above the viewport; the oldest row spans -100 to 700.
    const { el, items, land, scrollTop } = mount(300)
    expect(screenBox(el, 'hlt-a3')).toEqual({ top: -100, bottom: 700 })
    // The page brings only the prompt u0: the turn now starts with it (150px)
    // and keeps its last message, so its key flips to the lead's.
    heightByKey['row-u0'] = 950
    land([items[0], items[1], { id: 'row-u0', lead: 'u0', tail: 'a3' }])
    // Pre-fix: 300. The replies the reader saw moved down by the prompt.
    expect(scrollTop()).toBe(300 + 150)
    expect(screenBox(el, 'row-u0')?.bottom).toBe(700)
  })

  it('holds a reader on the oldest row when its prompt lands with an older turn', () => {
    // The page also brings an older turn, which becomes the new oldest row
    // below the reader. The count grows.
    const { el, items, land, scrollTop } = mount(300)
    heightByKey['row-u0'] = 950
    land([items[0], items[1], { id: 'row-u0', lead: 'u0', tail: 'a3' }, { id: 'hlt-z2', lead: 'z1', tail: 'z2' }])
    expect(scrollTop()).toBe(300 + 150)
    expect(screenBox(el, 'row-u0')?.bottom).toBe(700)
  })

  it('DISCRIMINATOR: a key flip with the lead held keeps the row top where it was', () => {
    // An older turn becomes the oldest row, so the formerly headless turn is
    // keyed by its lead now. It took nothing at its head; 50px more at its
    // bottom must not move the reader.
    const { el, items, land, scrollTop } = mount(300)
    heightByKey['row-a1'] = 850
    land([items[0], items[1], { id: 'row-a1', lead: 'a1', tail: 'a3' }, { id: 'hlt-z2', lead: 'z1', tail: 'z2' }])
    expect(scrollTop()).toBe(300)
    expect(screenBox(el, 'row-a1')?.top).toBe(-100)
  })

  it('leaves a reader on a newer row above the oldest one where they are', () => {
    // Reading the second newer row (-50 to 50 on screen); the oldest row
    // starts below it, at 50.
    const { el, items, land, scrollTop } = mount(150)
    heightByKey['row-u0'] = 950
    land([items[0], items[1], { id: 'row-u0', lead: 'u0', tail: 'a3' }])
    expect(scrollTop()).toBe(150)
    expect(screenBox(el, 'row-u6')?.top).toBe(-50)
  })
})
