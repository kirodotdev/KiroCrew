/**
 * The whole contract of the live cards' fit (`browserLiveFit.ts`), as tables: what the
 * frame's height, its width and the header's sticky `top` are in every state the chat can
 * put a card in. First the decision alone (`fitFrame` and `frameBoxStyle`, pure), then the
 * hook on a laid-out page, for both cards, with the card's spring running and settled.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { useRef } from 'react'

import { FALLBACK_MAX_HEIGHT, FIT_MARGIN_PX, MIN_FRAME_PX, fitFrame, frameBoxStyle, useFrameFit, type FitReading } from '../pages/chat/browserLiveFit'
import { CLEARANCE_GAP_PX } from '../pages/chat/browserLiveClearance'

const CHROME = 80
const PAGE: FitReading = { view: 858, padding: 0, overlay: 90, overlayClear: 98, below: 0, chrome: CHROME }

/** The box CSS makes of `frameBoxStyle`: as wide as the column, narrowed to the cap. */
function boxOf(frame: { w: number; h: number }, cap: number | null, column: number) {
  const style = frameBoxStyle(frame, cap)
  const [w, h] = String(style.aspectRatio).split(' / ').map(Number)
  const narrowed = /^calc\((\d+)px \* ([\d.]+)\)$/.exec(String(style.maxWidth))!
  const width = Math.min(column, Number(narrowed[1]) * Number(narrowed[2]))
  return { width: Math.round(width), height: Math.round(width * h / w) }
}

describe('fitFrame', () => {
  // The room: 858 - 98 (title row, prompt and gap) - 80 - 16 = 664, less what is below,
  // down to 60% of it: 398.
  it.each([
    ['plenty of room', { below: 0 }, 664],
    ['room for one px over the floor', { below: 265 }, 399],
    ['exactly the floor', { below: 266 }, 398],
    ['less than the floor', { below: 267 }, 398],
    ['exactly no room', { below: 664 }, 398],
    ['rows that leave the pane exactly 0', { below: 760 }, 398],
    ['rows taller than the pane', { below: 5000 }, 398],
    ['a pane whose 60% is just over 160 px', { view: 462, below: 5000 }, 160],
    ['a pane whose 60% is under 160 px', { view: 420, below: 5000 }, MIN_FRAME_PX],
    ['that pane with nothing under the card', { view: 420, below: 0 }, 226],
    ['an overlay taller than the pane', { overlay: 900, overlayClear: 908 }, MIN_FRAME_PX],
    ['a scroller with no height', { view: 0 }, null],
    ['a scroller that cannot be read', { view: Number.NaN }, null],
  ])('%s', (_state, over, maxHeight) => {
    expect(fitFrame({ ...PAGE, ...over }).maxHeight).toBe(maxHeight)
  })

  it.each([
    // padding, overlay, the header's `top`, where that is from the scroller's edge
    ['the chat page, title row and pinned prompt', 0, 90, 90, 90],
    ['a phone, title in the bar, pinned prompt', 0, 41, 41, 41],
    ['a split pane, pinned prompt', 12, 41, 29, 41],
    ['a split pane, a prompt half pushed out', 12, 11.5, 0, 12],
    ['a split pane, nothing pinned', 12, 0, 0, 12],
    ['a crewmate\'s chat, name row', 121, 0, 0, 121],
  ])('the header stops right under what floats there: %s', (_host, padding, overlay, top, edge) => {
    const { topInset } = fitFrame({ ...PAGE, padding, overlay, overlayClear: overlay && overlay + CLEARANCE_GAP_PX })
    expect(topInset).toBe(top)
    expect(topInset + padding).toBe(edge)
  })

  // Every host, overlay and padding, as rows come in under the card a pixel at a time.
  const OVERLAYS = { none: 0, 'title row': 56, 'pinned prompt': 41, both: 90, 'taller than the pane': 900 }
  const states = [858, 809, 379, 120].flatMap(view => [0, 12, 121].flatMap(padding => Object.entries(OVERLAYS).map(
    ([name, overlay]) => [view, padding, name, overlay] as const)))
  it.each(states)('holds in a %i px pane with %i px of padding and overlay: %s', (view, padding, _name, overlay) => {
    const read = (below: number) => ({ view, padding, overlay, overlayClear: overlay && overlay + CLEARANCE_GAP_PX, below, chrome: CHROME })
    const full = view - Math.max(overlay && overlay + CLEARANCE_GAP_PX, padding) - CHROME - FIT_MARGIN_PX
    const floor = Math.max(MIN_FRAME_PX, Math.floor(0.6 * full))
    let last = Infinity
    for (let below = 0; below <= view + 200; below += 1) {
      const { maxHeight, topInset } = fitFrame(read(below))
      const cap = maxHeight!
      // Never under the floor; over the floor, never more than the pane has free.
      expect(cap).toBeGreaterThanOrEqual(floor)
      if (cap > floor) {
        const cardTop = view - below - CHROME - cap
        // Following the tail, the card starts below the header's stop, so the header
        // stands at the card's top and covers none of the frame.
        expect(cardTop).toBeGreaterThanOrEqual(topInset + padding + FIT_MARGIN_PX)
      }
      // No jump: a pixel less room takes at most a pixel, and never gives one.
      expect(cap).toBeLessThanOrEqual(last)
      if (last !== Infinity) expect(last - cap).toBeLessThanOrEqual(1)
      last = cap
    }
    expect(last).toBe(floor)
  })
})

describe('the frame box at a cap', () => {
  it.each([
    // frame, column, cap, width, height
    ['wide, column-bound', { w: 1280, h: 800 }, 766, 664, 766, 479],
    ['4:3, height-bound', { w: 1024, h: 768 }, 766, 440, 587, 440],
    ['tall', { w: 390, h: 844 }, 766, 664, 307, 664],
    ['16:10 at the chat page\'s floor', { w: 1280, h: 800 }, 766, 398, 637, 398],
    ['16:10 in a short pane', { w: 1280, h: 800 }, 766, MIN_FRAME_PX, 256, 160],
    ['4:3 at the chat page\'s floor', { w: 1024, h: 768 }, 766, 398, 531, 398],
    ['4:3 in a short pane', { w: 1024, h: 768 }, 766, MIN_FRAME_PX, 213, 160],
    ['tall at the chat page\'s floor', { w: 390, h: 844 }, 766, 398, 184, 398],
    ['tall in a short pane', { w: 390, h: 844 }, 766, MIN_FRAME_PX, 74, 160],
    ['4:3 on a phone, column-bound', { w: 1024, h: 768 }, 326, 440, 326, 245],
    ['tall on a phone', { w: 390, h: 844 }, 326, 440, 203, 440],
    // The column, not the cap, makes this one shorter than the floor.
    ['very wide on a phone', { w: 1600, h: 400 }, 326, MIN_FRAME_PX, 326, 82],
  ])('%s', (_name, frame, column, cap, width, height) => {
    expect(boxOf(frame, cap, column)).toEqual({ width, height })
  })
})

describe('useFrameFit on a laid-out page', () => {
  /** What each observer watches, so a test can say what the browser would report. */
  let observers: { watched: Set<Element>; fire: () => void }[] = []
  beforeEach(() => {
    observers = []
    vi.stubGlobal('ResizeObserver', class {
      watched = new Set<Element>()
      fire: () => void
      constructor(cb: () => void) { this.fire = cb; observers.push(this) }
      observe(el: Element) { this.watched.add(el) }
      unobserve(el: Element) { this.watched.delete(el) }
      disconnect() { this.watched.clear() }
    })
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  interface World { view: number; padding: number; overlays: Record<string, number>; rows: number[]; moving: boolean }
  const box = (top: number, height: number) => ({ top, bottom: top + height, left: 0, right: 800, width: 800, height, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

  function Card({ fitBelow }: { fitBelow: boolean }) {
    const card = useRef<HTMLDivElement>(null)
    const frame = useRef<HTMLDivElement>(null)
    const fit = useFrameFit(card, frame, { fitBelow })
    return (
      <div data-testid="row">
        <div ref={card} data-testid="card">
          <div data-testid="head" style={{ top: fit.topInset }} />
          <div ref={frame} data-testid="frame" style={frameBoxStyle({ w: 1024, h: 768 }, fit.maxHeight)} />
        </div>
      </div>
    )
  }

  /** The page: a scroller at 40 px from the window's top, the overlays over it, and the
   *  card's row (500 px, the frame 420 of it) at 100 with *rows* after it. `moving` puts
   *  the card's own rects in the middle of its spring. */
  function lay(world: World, fitBelow: boolean) {
    const scroller = document.createElement('div')
    scroller.style.cssText = `overflow-y: auto; padding-top: ${world.padding}px`
    Object.defineProperty(scroller, 'clientHeight', { get: () => world.view })
    document.body.append(scroller)
    for (const [name, bottom] of Object.entries(world.overlays)) {
      const el = document.createElement('div')
      if (name === 'title') el.setAttribute('data-transcript-top-overlay', '')
      else el.setAttribute('data-testid', 'pinned-prompt')
      el.dataset.bottom = String(bottom)
      document.body.append(el)
    }
    const id = (el: Element) => el.getAttribute('data-testid')
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this === scroller) return box(40, world.view)
      if (this.dataset.bottom) return box(40, Number(this.dataset.bottom))
      if (id(this) === 'row' || this.firstElementChild && id(this.firstElementChild) === 'row') return box(140, 500)
      if (id(this) === 'card') return world.moving ? box(180, 400) : box(140, 500)
      if (this.dataset.row) {
        const before = world.rows.slice(0, Number(this.dataset.row)).reduce((a, b) => a + b, 0)
        return box(640 + before, world.rows[Number(this.dataset.row)])
      }
      return box(0, 0)
    })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return id(this) === 'card' ? 500 : id(this) === 'frame' ? 420 : 0
    })
    const addRow = (i: number) => {
      const el = document.createElement('div')
      el.dataset.row = String(i)
      scroller.append(el)
      return el
    }
    const host = document.createElement('div')
    scroller.append(host)
    world.rows.forEach((_, i) => addRow(i))
    render(<Card fitBelow={fitBelow} />, { container: host })
    return { scroller, addRow }
  }
  const got = () => ({ cap: screen.getByTestId('frame').style.maxHeight, top: screen.getByTestId('head').style.top })

  // `full` is the cap with nothing under the card, `floor` the least rows under it leave.
  const HOSTS: Record<string, Omit<World, 'rows' | 'moving'> & { stop: number; full: number; floor: number }> = {
    'the chat page': { view: 858, padding: 0, overlays: { title: 56, prompt: 90 }, stop: 90, full: 664, floor: 398 },
    'a phone': { view: 700, padding: 0, overlays: { prompt: 41 }, stop: 41, full: 555, floor: 333 },
    'a split pane': { view: 809, padding: 12, overlays: { prompt: 41 }, stop: 29, full: 664, floor: 398 },
    'a split pane, nothing pinned': { view: 809, padding: 12, overlays: {}, stop: 0, full: 701, floor: 420 },
    'a short stacked pane': { view: 379, padding: 12, overlays: { prompt: 41 }, stop: 29, full: 234, floor: 160 },
    'a crewmate\'s chat': { view: 850, padding: 121, overlays: {}, stop: 0, full: 633, floor: 379 },
    'an overlay taller than the pane': { view: 379, padding: 12, overlays: { prompt: 900 }, stop: 888, full: 160, floor: 160 },
  }
  const ROWS: Record<string, number[]> = { none: [], some: [60, 100], 'more than the pane': [60, 1200] }
  const table = Object.keys(HOSTS).flatMap(host => Object.keys(ROWS).flatMap(rows => ([['desktop', true], ['browser', false]] as const).map(
    ([card, fitBelow]) => [host, rows, card, fitBelow] as const)))

  it.each(table)('%s, rows under the card: %s, the %s card', (host, rows, _card, fitBelow) => {
    const { stop, full, floor, ...world } = HOSTS[host]
    // Rows under the browser card never shrink it: it takes `full` in every row of the table.
    const cap = fitBelow ? Math.max(floor, full - ROWS[rows].reduce((a, b) => a + b, 0)) : full
    const want = { cap: `${cap}px`, top: `${stop}px` }
    lay({ ...world, rows: ROWS[rows], moving: false }, fitBelow)
    expect(got()).toEqual(want)
    cleanup()
    document.body.replaceChildren()
    vi.restoreAllMocks()
    // The same page while the card's spring runs reads the same.
    lay({ ...world, rows: ROWS[rows], moving: true }, fitBelow)
    expect(got()).toEqual(want)
  })

  it('a card that mounts in a hidden pane is measured once the pane shows', () => {
    const { stop: _stop, full, floor: _floor, ...world } = HOSTS['a split pane']
    const hidden = { ...world, view: 0, rows: [], moving: false }
    const { scroller } = lay(hidden, true)
    expect(got().cap).toBe(FALLBACK_MAX_HEIGHT)
    hidden.view = 809
    act(() => { for (const o of observers) if (o.watched.has(scroller)) o.fire() })
    expect(got()).toEqual({ cap: `${full}px`, top: '29px' })
  })

  it('a row that comes in under the card is watched, so its growth re-fits the frame with no scroll', async () => {
    const { stop: _stop, full: _full, floor: _floor, ...host } = HOSTS['the chat page']
    const world = { ...host, rows: [] as number[], moving: false }
    const { addRow } = lay(world, true)
    expect(got().cap).toBe('664px')
    world.rows.push(40)
    const row = addRow(0)
    await act(async () => { await Promise.resolve() })
    world.rows[0] = 200
    act(() => { for (const o of observers) if (o.watched.has(row)) o.fire() })
    expect(got().cap).toBe('464px')
  })
})
