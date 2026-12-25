import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RowMotion, type RowHost } from './rowMotion'
import type { CardParts } from './trayMotion'

// A wide page laid out the way the browser lays out the tray (jsdom has no layout): its area, the
// tray centred in it and moved by its pin, the count and the end controls (FIXED px), the row's
// view as wide as its cards up to what the tray may take, and the slots and cards on it. The numbers
// are the multi-chromium-light-1280 run's: area 74 to 1280, a tray 704 px wide at 325 that grows to
// its 960 px cap as a card opens, so its right edge reaches the area's (1264) and the tray is kept
// inside it, 21 px to the left of where it stood. While a motion runs the row's content is held at
// the width the tray is laid out at for it (its min-width), and a moving card is drawn by its
// translate and its cover's scale (`cardFrame`).
const AREA = { l: 74, r: 1280 }, FIXED = 176, BLEED = 8, GAP = 10, CAP = 960, SIDE = 16, COUNT = 148

function page(ids: string[]) {
  const area = document.createElement('section'), tray = document.createElement('div'), strip = document.createElement('div'), content = document.createElement('div')
  area.dataset.testid = 'decision-tray-area'
  area.appendChild(tray); tray.appendChild(strip); strip.appendChild(content); document.body.appendChild(area)
  const parts = new Map<string, CardParts>()
  for (const id of ids) {
    const slot = document.createElement('div'), card = document.createElement('article')
    const cover = document.createElement('div'), small = document.createElement('button'), large = document.createElement('div')
    slot.style.width = '164px'
    slot.dataset.w = '164'
    card.append(cover, small, large); slot.appendChild(card); content.appendChild(slot)
    parts.set(id, { tray, strip, slot, card, small, large, rider: null, title: null, cover })
  }
  const slots = () => [...content.children] as HTMLElement[]
  const total = () => Math.max(slots().reduce((s, e) => s + parseFloat(e.style.width) + GAP, -GAP) + 2 * BLEED, parseFloat(content.style.minWidth) || 0)
  const view = () => Math.min(total(), Math.min(CAP, AREA.r - AREA.l - 2 * SIDE) - FIXED)
  const trayW = () => FIXED + view()
  const pin = () => { const m = tray.style.transform.match(/translateX\(([-\d.]+)px\)/); return m ? +m[1] : 0 }
  const trayL = () => AREA.l + SIDE + (AREA.r - AREA.l - 2 * SIDE - trayW()) / 2 + pin()
  let scroll = 0
  Object.defineProperty(strip, 'scrollLeft', { configurable: true, get: () => scroll, set: (v: number) => { scroll = Math.max(0, Math.min(v, total() - view())) } })
  Object.defineProperty(strip, 'clientWidth', { configurable: true, get: () => view() })
  Object.defineProperty(content, 'scrollWidth', { configurable: true, get: () => total() })
  const rect = (l: number, t: number, w: number, h: number) => ({ left: l, top: t, width: w, height: h, right: l + w, bottom: t + h, x: l, y: t, toJSON: () => ({}) }) as DOMRect
  const slotL = (e: HTMLElement) => {
    let x = trayL() + COUNT + BLEED - scroll
    for (const o of slots()) { if (o === e) break; x += parseFloat(o.style.width) + GAP }
    const tx = e.style.translate ? parseFloat(e.style.translate) : 0
    return x + tx
  }
  const box = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this === area) return rect(AREA.l, 660, AREA.r - AREA.l, 140)
    if (this === tray) return rect(trayL(), 660, trayW(), 126)
    if (this === strip) return rect(trayL() + COUNT, 666, view(), 110)
    if (this.parentElement === content) return rect(slotL(this), 680, parseFloat(this.style.width), 96)
    if (this.tagName === 'ARTICLE') {
      const slot = this.parentElement as HTMLElement
      if (this.style.position === 'absolute') {
        // The box it is drawn at: its own box moved by its translate, as wide as its cover is scaled to.
        const tx = Number(/translateX\(([-\d.]+)px\)/.exec(this.style.transform)?.[1] ?? 0)
        const sx = Number(/scale\(([\d.]+),/.exec((this.firstElementChild as HTMLElement).style.transform)?.[1] ?? 1)
        return rect(trayL() + parseFloat(this.style.left) + tx, 0, parseFloat(this.style.width) * sx, parseFloat(this.style.height))
      }
      return rect(slotL(slot), 680, parseFloat(slot.style.width), 96)
    }
    return rect(0, 0, 0, 0)
  })
  const host: RowHost = {
    tray, strip, content, gap: GAP, narrow: false, reduced: false, w0: 164,
    order: ids.map(id => ({ id, parts: parts.get(id) as CardParts })),
    fresh: id => parts.get(id) ?? null,
  }
  const left = (id: string) => (parts.get(id) as CardParts).card.getBoundingClientRect().left
  return { host, parts, left, trayL, box }
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }) })
const jsdomAnimate = HTMLElement.prototype.animate
beforeEach(() => { HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); document.body.replaceChildren(); HTMLElement.prototype.animate = jsdomAnimate })

describe('a card opening as its tray grows into its area\u2019s edge', () => {
  it.each([
    ['three cards (the row then fits)', ['a', 'b', 'c'], 325, 304],
    ['four cards (the row then scrolls)', ['a', 'b', 'c', 'd'], 238, 238],
  ])('%s: ends where the open card rests, the frame after the motion does not move it', (_n, ids, l0, l1) => {
    const { host, left, trayL } = page(ids)
    expect(trayL()).toBeCloseTo(l0, 5)
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 214 })
    const xs: number[] = [left('a')]
    for (let i = 0; i < 40 && d.busy; i++) { vi.advanceTimersByTime(1000 / 60); xs.push(left('a')) }
    expect(d.busy).toBe(false)
    // The open card at rest on its slot, as the tray lays it out once every motion has ended.
    d.still(host, 'a', 420, 214)
    xs.push(left('a'))
    // The tray was kept inside its area: it stands left of where it stood.
    expect(trayL()).toBeCloseTo(l1, 1)
    const steps = xs.slice(1).map((v, i) => Math.abs(v - xs[i]))
    // No step is what the area's edge moved the tray by, drawn in one frame.
    expect(Math.max(...steps)).toBeLessThan(0.35 * Math.max(21, Math.abs(l1 - l0)))
    expect(Math.abs(xs[xs.length - 1] - xs[xs.length - 2])).toBeLessThan(0.5)
  })
})

describe('a card that opens while the row slides it into view', () => {
  // fast5's row: 24 cards, the 13th past the row's end, so the row scrolls some 1500 px to it as it opens.
  const ids = Array.from({ length: 24 }, (_, i) => `k${i}`)
  // The fake clock draws a frame every 16 ms: one frame per step.
  const FRAME = 16
  /** Each frame's growth of *open*'s width; with *cut*, *next* opens after that many frames and the record ends there. */
  const growth = (open: string, cut: number | null = null, next = '') => {
    const { host, parts, box } = page(ids)
    const width = () => (parts.get(open) as CardParts).card.getBoundingClientRect().width
    const d = new RowMotion()
    d.go(host, { id: open, W: 420, H: 214 })
    const ws = [width()]
    for (let i = 0; i < 60 && d.busy; i++) {
      if (i === cut) d.go(host, { id: next, W: 420, H: 214 })
      vi.advanceTimersByTime(FRAME)
      ws.push(width())
      if (cut != null && i >= cut) break
    }
    d.stopAll()
    box.mockRestore()
    document.body.replaceChildren()
    return ws.slice(1).map((v, i) => v - ws[i])
  }

  it('grows on its own curve, never at the speed of the slide, whether it opens fully or is cut short', () => {
    // A card in view needs no slide: its largest step is the open's own.
    const own = Math.max(...growth('k1'))
    expect(own).toBeGreaterThan(20)
    // fast5 clicks the next card 11 frames after the first, while the first has only just come into view.
    for (const steps of [growth('k12'), growth('k12', 11, 'k13')]) expect(Math.max(...steps)).toBeLessThan(own * 1.15 + 2)
  })
})

describe('a window whose row is narrower than an open card', () => {
  const was = { ...AREA }
  beforeEach(() => { Object.assign(AREA, { l: 0, r: 600 }) })
  afterEach(() => { Object.assign(AREA, was) })

  it('grows to its full width and back with no jump on the last or the first frame', () => {
    const { host, parts } = page(['a', 'b', 'c', 'd', 'e'])
    const card = (parts.get('a') as CardParts).card, width = () => card.getBoundingClientRect().width
    const d = new RowMotion()
    const record = () => {
      const ws = [width()]
      for (let i = 0; i < 60 && d.busy; i++) { vi.advanceTimersByTime(16); ws.push(width()) }
      return ws.slice(1).map((v, i) => Math.abs(v - ws[i]))
    }
    d.go(host, { id: 'a', W: 420, H: 214 })
    const open = record()
    expect(width()).toBeCloseTo(420, 0)
    expect(open.at(-1)).toBeLessThan(3)
    d.go(host, null)
    const first = Math.abs(width() - 420)
    expect(first).toBeLessThan(12)
    record()
    expect(width()).toBeCloseTo(164, 0)
  })

  it('never draws a card beside the tray: one the row slides in or out shows only as far as its edge is in the row', () => {
    // A side panel leaves the row much less than an open card.
    AREA.r = 460
    const { host, parts, trayL } = page(['a', 'b', 'c', 'd', 'e'])
    const d = new RowMotion()
    let most = 0
    const go = (id: string) => {
      d.go(host, { id, W: 420, H: 214 })
      for (let i = 0; i < 60 && d.busy; i++) {
        vi.advanceTimersByTime(16)
        const end = trayL() + COUNT + host.strip.clientWidth - BLEED
        for (const p of parts.values()) {
          if (p.card.style.position !== 'absolute') continue
          const r = p.card.getBoundingClientRect(), cut = /inset\(\S+ ([\d.]+)px/.exec(p.card.style.clipPath)
          // What shows of a card whose left edge is past the row's end.
          if (r.left > end) most = Math.max(most, Math.min(r.width, parseFloat(p.card.style.width) - (cut ? +cut[1] : 0)))
        }
      }
    }
    for (const id of ['a', 'b', 'c', 'b', 'a']) go(id)
    expect(most).toBeLessThan(1)
    expect((parts.get('a') as CardParts).card.getBoundingClientRect().width).toBeCloseTo(420, 0)
  })

  it('closes a card reached by several switches to the scroll the first one opened at', () => {
    const { host } = page(['a', 'b', 'c', 'd', 'e'])
    const d = new RowMotion()
    const run = (id: string | null) => { d.go(host, id ? { id, W: 420, H: 214 } : null); vi.advanceTimersByTime(1000) }
    for (const id of ['a', 'b', 'c', 'a']) run(id)
    run(null)
    expect(host.strip.scrollLeft).toBe(0)
  })
})
