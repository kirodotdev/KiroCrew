/**
 * A chat that is hidden and shown again comes back where the reader left it.
 *
 * On a browser's first visit the setup gate hides the drawn app (`display: none`)
 * until it knows whether setup is done, and shows it again. A hidden pane reports
 * a width and a height of 0 and reads `scrollTop` 0, and it comes back with the
 * offset it had. None of those zeros describes the reader or the column.
 *
 * The parts run together here as the chat page wires them (the width scope, the
 * shell and the virtualizer), over a small layout: a fixed column, rows of one
 * height, and an engine that keeps a hidden scroller's offset for its return.
 */
import { useRef } from 'react'
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DisplayItem } from '../pages/chat/types'
import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'
import TranscriptScrollShell, { PANE_WIDTH_PROPERTY, useTranscriptWidth } from '../pages/chat/TranscriptScrollShell'
import VirtualTranscript from '../chat-core/transcript/VirtualTranscript'

const WIDTH = 700
const VIEW = 400
/** Half of what an unmeasured row is priced at, so a lost measurement shows. */
const ROW = 50
const HEADER = 64
/** Past the width's rest and its settle, so a hidden width would be taken. */
const LONG = 600

const items = (n: number, from = 0): DisplayItem[] => Array.from({ length: n }, (_, i) => ({
  kind: 'single', idx: i, msg: { role: 'assistant', content: 'text', ts: `m${from + i}` },
}))
const keyOf = (it: DisplayItem) => (it.kind === 'single' ? `row-${it.msg.ts}` : '')

interface HostProps { rows: DisplayItem[]; hidden?: boolean }

/** Every width scope the chat page's host rendered. */
let scopes = new Set<number>()

function MainHost({ rows, hidden = false }: HostProps) {
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const { widthBucket, canMeasure, bindScroller } = useTranscriptWidth()
  scopes.add(widthBucket)
  const virt = useVirtualChat({
    items: rows, getKey: keyOf, getStableId: keyOf, sessionId: 'main',
    heightScopeKey: `main:tables1:w${widthBucket}`, canMeasure, estimatedHeight: 100,
    externalScrollerRef: scrollerRef, runActive: false,
  })
  return (
    <div style={{ display: hidden ? 'none' : 'contents' }}>
      <TranscriptScrollShell scrollerRef={scrollerRef} onScrollerElement={bindScroller} virt={virt} onScroll={() => {}}>
        {virt.virtualItems.map(row => <div key={row.key} ref={virt.measureRef(row.index)} data-display-index={row.index} />)}
      </TranscriptScrollShell>
    </div>
  )
}

function PaneHost({ rows, hidden = false }: HostProps) {
  return (
    <div style={{ display: hidden ? 'none' : 'contents' }}>
      <VirtualTranscript items={rows} renderRow={() => <span />} sessionId="pane:main" running={false} />
    </div>
  )
}

// ---- The layout ----

const scrollerIn = (root: ParentNode) => root.querySelector<HTMLElement>('.chat-container')!
const isHidden = (el: Element) => el.closest('[style*="display: none"]') !== null
/** The height a child of the scroller takes. */
const boxHeight = (el: HTMLElement): number =>
  el.dataset.displayIndex !== undefined ? ROW : el.className === 'h-16' ? HEADER : Number.parseFloat(el.style.height) || 0
const contentHeight = (sc: HTMLElement) => ([...sc.children] as HTMLElement[]).reduce((sum, c) => sum + boxHeight(c), 0)
const frames = new Map<number, FrameRequestCallback>()
let frameId = 0
/** The scrollers whose offset moved since their last scroll event. */
let scrolled = new Set<HTMLElement>()
/** Each scroller's offset. The engine keeps it while the pane is hidden. */
const offsets = new WeakMap<Element, number>()
function moveTo(sc: HTMLElement, top: number): void {
  const next = Math.max(0, Math.min(top, contentHeight(sc) - VIEW))
  if (next !== offsets.get(sc)) scrolled.add(sc)
  offsets.set(sc, next)
}
/** The offset a laid-out scroller has: content that shrank has clamped it. */
function offsetOf(sc: HTMLElement): number {
  moveTo(sc, offsets.get(sc) ?? 0)
  return offsets.get(sc)!
}

class Observer {
  static all = new Set<Observer>()
  private seen = new Map<Element, string>()
  constructor(readonly callback: ResizeObserverCallback) { Observer.all.add(this) }
  observe(el: Element) { this.seen.set(el, '') }
  unobserve(el: Element) { this.seen.delete(el) }
  disconnect() { this.seen.clear(); Observer.all.delete(this) }
  /** Report every target whose size is not the one last reported. */
  deliver(): boolean {
    const due = [...this.seen.keys()].filter(el => el.isConnected && this.seen.get(el) !== sizeOf(el))
    for (const el of due) this.seen.set(el, sizeOf(el))
    if (due.length) this.callback(due.map(target => ({ target })) as unknown as ResizeObserverEntry[], this as unknown as ResizeObserver)
    return due.length > 0
  }
}
const sizeOf = (el: Element) => `${(el as HTMLElement).clientWidth}x${el.getBoundingClientRect().height}`

/** One frame of the browser: scroll events, animation frames, then the observers. */
function frame() {
  act(() => {
    vi.advanceTimersByTime(16)
    const moved = [...scrolled]
    scrolled = new Set()
    for (const el of moved) el.dispatchEvent(new Event('scroll'))
    const due = [...frames.values()]
    frames.clear()
    for (const cb of due) cb(performance.now())
  })
  for (let pass = 0; pass < 8; pass++) {
    let any = false
    act(() => { for (const o of [...Observer.all]) any = o.deliver() || any })
    if (!any) return
  }
}
const run = (ms: number) => { for (let t = 0; t < ms; t += 16) frame() }

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  frames.clear()
  scrolled = new Set()
  scopes = new Set()
  Observer.all.clear()
  vi.stubGlobal('ResizeObserver', Observer)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++frameId, cb); return frameId })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
  const proto = HTMLElement.prototype
  const isScroller = (el: Element) => el.classList.contains('chat-container')
  vi.spyOn(proto, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return isHidden(this) ? 0 : WIDTH })
  vi.spyOn(proto, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isHidden(this) || !isScroller(this) ? 0 : VIEW })
  vi.spyOn(proto, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isHidden(this) || !isScroller(this) ? 0 : contentHeight(this) })
  vi.spyOn(proto, 'scrollTop', 'get').mockImplementation(function (this: HTMLElement) { return isHidden(this) ? 0 : offsetOf(this) })
  vi.spyOn(proto, 'scrollTop', 'set').mockImplementation(function (this: HTMLElement, top: number) {
    if (!isHidden(this)) moveTo(this, top)
  })
  vi.spyOn(proto, 'scrollTo').mockImplementation(function (this: HTMLElement, to?: unknown) { this.scrollTop = (to as ScrollToOptions).top ?? 0 } as typeof proto.scrollTo)
  vi.spyOn(proto, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const sc = this.closest<HTMLElement>('.chat-container')
    let top = 0
    let height = 0
    if (sc && !isHidden(this)) {
      if (sc === this) height = VIEW
      else if (this.parentElement === sc) {
        for (const c of [...sc.children] as HTMLElement[]) { if (c === this) break; top += boxHeight(c) }
        top -= offsetOf(sc)
        height = boxHeight(this)
      }
    }
    return { x: 0, y: top, top, bottom: top + height, left: 0, right: WIDTH, width: WIDTH, height, toJSON() {} }
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  localStorage.clear()
})

/** How far the newest message's end is below the view: 0 at the end. */
const belowView = (sc: HTMLElement) => sc.scrollHeight - sc.clientHeight - sc.scrollTop
/** Which row is at the top of the view, and where. */
const topRow = (sc: HTMLElement) => {
  const row = [...sc.querySelectorAll<HTMLElement>('[data-display-index]')].find(r => r.getBoundingClientRect().bottom > 0)!
  return { row: Number(row.dataset.displayIndex), top: row.getBoundingClientRect().top }
}

describe.each([['the chat page', MainHost], ['a chat pane', PaneHost]] as const)('%s hidden and shown again', (_name, Host) => {
  function open(n: number, hidden = false) {
    const view = render(<Host rows={items(n)} hidden={hidden} />)
    run(LONG)
    return { view, sc: scrollerIn(view.container) }
  }

  it('stays at the newest message, in every frame', () => {
    const { view, sc } = open(60)
    expect(belowView(sc)).toBe(0)
    view.rerender(<Host rows={items(60)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(60)} />)
    const seen = [belowView(sc)]
    for (let i = 0; i < 40; i++) { frame(); seen.push(belowView(sc)) }
    expect(new Set(seen)).toEqual(new Set([0]))
  })

  it('keeps the width its rows were measured at', () => {
    const { view, sc } = open(60)
    const total = contentHeight(sc)
    view.rerender(<Host rows={items(60)} hidden />)
    run(LONG)
    expect(contentHeight(sc)).toBe(total)
    expect(sc.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe(`${WIDTH}px`)
    expect(scopes).not.toContain(0)
  })

  it('goes on to the newest message when rows arrived while it was hidden', () => {
    const { view, sc } = open(30)
    view.rerender(<Host rows={items(30)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(50)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(50)} />)
    run(LONG)
    expect(belowView(sc)).toBe(0)
    expect(sc.querySelector('[data-display-index="49"]')).not.toBeNull()
  })

  it('stays at the newest message when older ones arrived above while it was hidden', () => {
    const { view, sc } = open(30)
    view.rerender(<Host rows={items(30)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(60, -30)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(60, -30)} />)
    run(LONG)
    expect(belowView(sc)).toBe(0)
    expect(sc.querySelector('[data-display-index="59"]')).not.toBeNull()
  })

  it('returns a reader who had scrolled up to their row', () => {
    const { view, sc } = open(60)
    act(() => {
      sc.dispatchEvent(new WheelEvent('wheel', { deltaY: -900 }))
      sc.scrollTop -= 920
    })
    run(LONG)
    const before = topRow(sc)
    view.rerender(<Host rows={items(60)} hidden />)
    run(LONG)
    view.rerender(<Host rows={items(60)} />)
    run(LONG)
    const after = topRow(sc)
    expect(after.row).toBe(before.row)
    // The restore stops correcting within 1.5 px of the row's place.
    expect(Math.abs(after.top - before.top)).toBeLessThanOrEqual(1.5)
  })

  it('opens at the newest message when it was hidden from the start', () => {
    const { view, sc } = open(60, true)
    view.rerender(<Host rows={items(60)} />)
    run(LONG)
    expect(belowView(sc)).toBe(0)
    expect(sc.querySelector('[data-display-index="59"]')).not.toBeNull()
    expect(scopes).not.toContain(0)
  })
})
