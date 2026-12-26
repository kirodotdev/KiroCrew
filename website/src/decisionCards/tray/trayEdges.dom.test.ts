import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RowMotion, type RowHost } from './rowMotion'
import type { CardParts } from './trayMotion'

// A wide page whose row is capped to a whole number of cards (`DecisionTray`'s measure sets the
// row box's max-width, its two bleeds included), laid out the way the browser lays it out (jsdom
// has no layout): the tray centred in its area and moved by its pin, the count and end controls
// FIXED px, the row's view as wide as its cards up to the cap. The row scrolls before and after a
// card opens, so the tray is as wide before, during and after the open.
const AREA = { l: 0, r: 1280 }, FIXED = 176, BLEED = 8, GAP = 10, SIDE = 16, COUNT = 148, FADE = 28, SMALL = 164
const CAP_PX = 3 * (SMALL + GAP) - GAP + FADE + 2 * BLEED

function page(ids: string[]) {
  const area = document.createElement('section'), tray = document.createElement('div'), box = document.createElement('div')
  const strip = document.createElement('div'), content = document.createElement('div')
  area.dataset.testid = 'decision-tray-area'
  box.style.maxWidth = `${CAP_PX}px`
  area.appendChild(tray); tray.appendChild(box); box.appendChild(strip); strip.appendChild(content); document.body.appendChild(area)
  const parts = new Map<string, CardParts>()
  for (const id of ids) {
    const slot = document.createElement('div'), card = document.createElement('article')
    const cover = document.createElement('div'), small = document.createElement('button'), large = document.createElement('div')
    slot.style.width = `${SMALL}px`
    card.append(cover, small, large); slot.appendChild(card); content.appendChild(slot)
    parts.set(id, { tray, strip, slot, card, small, large, rider: null, title: null, cover })
  }
  const slots = () => [...content.children] as HTMLElement[]
  const total = () => Math.max(slots().reduce((s, e) => s + parseFloat(e.style.width) + GAP, -GAP) + 2 * BLEED, parseFloat(content.style.minWidth) || 0)
  const view = () => Math.min(total(), CAP_PX)
  const trayW = () => FIXED + view()
  const pin = () => { const m = tray.style.transform.match(/translateX\(([-\d.]+)px\)/); return m ? +m[1] : 0 }
  const centre = AREA.l + SIDE + (AREA.r - AREA.l - 2 * SIDE) / 2
  const trayL = () => centre - trayW() / 2 + pin()
  let scroll = 0
  Object.defineProperty(strip, 'scrollLeft', { configurable: true, get: () => scroll, set: (v: number) => { scroll = Math.max(0, Math.min(v, total() - view())) } })
  Object.defineProperty(strip, 'clientWidth', { configurable: true, get: () => view() })
  Object.defineProperty(content, 'scrollWidth', { configurable: true, get: () => total() })
  const rect = (l: number, t: number, w: number, h: number) => ({ left: l, top: t, width: w, height: h, right: l + w, bottom: t + h, x: l, y: t, toJSON: () => ({}) }) as DOMRect
  const slotL = (e: HTMLElement) => {
    let x = trayL() + COUNT + BLEED - scroll
    for (const o of slots()) { if (o === e) break; x += parseFloat(o.style.width) + GAP }
    return x + (e.style.translate ? parseFloat(e.style.translate) : 0)
  }
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this === area) return rect(AREA.l, 660, AREA.r - AREA.l, 140)
    if (this === tray) return rect(trayL(), 660, trayW(), 126)
    if (this === box || this === strip) return rect(trayL() + COUNT, 666, view(), 110)
    if (this.parentElement === content) return rect(slotL(this), 680, parseFloat(this.style.width), 96)
    if (this.tagName === 'ARTICLE') {
      const slot = this.parentElement as HTMLElement
      if (this.style.position === 'absolute') {
        const tx = Number(/translateX\(([-\d.]+)px\)/.exec(this.style.transform)?.[1] ?? 0)
        const sx = Number(/scale\(([\d.]+),/.exec((this.firstElementChild as HTMLElement).style.transform)?.[1] ?? 1)
        return rect(trayL() + parseFloat(this.style.left) + tx, 0, parseFloat(this.style.width) * sx, parseFloat(this.style.height))
      }
      return rect(slotL(slot), 680, parseFloat(slot.style.width), 96)
    }
    return rect(0, 0, 0, 0)
  })
  const host: RowHost = {
    tray, strip, content, gap: GAP, narrow: false, reduced: false, w0: SMALL,
    order: ids.map(id => ({ id, parts: parts.get(id) as CardParts })),
    fresh: id => parts.get(id) ?? null,
  }
  // The tray as drawn: its left edge, and its right edge from the width its pin is taken at.
  const edges = () => {
    const l = trayL(), p = tray.dataset.pin
    const w = p === undefined ? trayW() : 2 * (Number(p) + centre - l)
    return { l, r: l + w }
  }
  const rowEnd = () => trayL() + COUNT + view()
  const cardR = (id: string) => (parts.get(id) as CardParts).card.getBoundingClientRect().right
  return { host, edges, rowEnd, cardR }
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }) })
const jsdomAnimate = HTMLElement.prototype.animate
beforeEach(() => { HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); document.body.replaceChildren(); HTMLElement.prototype.animate = jsdomAnimate })

describe('a card opening on a row capped to a whole number of cards', () => {
  it.each([['the first card', 'a'], ['a card in the middle', 'b']])('%s: the tray\u2019s two edges stay where they stood, every frame and after', (_n, open) => {
    const { host, edges } = page(['a', 'b', 'c', 'd', 'e', 'f'])
    const e0 = edges()
    const d = new RowMotion()
    d.go(host, { id: open, W: 420, H: 214 })
    const seen = [edges()]
    for (let i = 0; i < 60 && d.busy; i++) { vi.advanceTimersByTime(1000 / 60); seen.push(edges()) }
    expect(d.busy).toBe(false)
    d.still(host, open, 420, 214)
    seen.push(edges())
    for (const e of seen) {
      expect(Math.abs(e.l - e0.l)).toBeLessThan(0.5)
      expect(Math.abs(e.r - e0.r)).toBeLessThan(0.5)
    }
  })
})

describe('a card opened past the end of a row capped to a whole number of cards', () => {
  it('is brought in until it stands a bleed clear of the row\u2019s faded end', () => {
    const { host, rowEnd, cardR } = page(['a', 'b', 'c', 'd', 'e', 'f'])
    const d = new RowMotion()
    d.go(host, { id: 'd', W: 420, H: 214 })
    for (let i = 0; i < 60 && d.busy; i++) vi.advanceTimersByTime(1000 / 60)
    expect(d.busy).toBe(false)
    d.still(host, 'd', 420, 214)
    // The row's own bleed, then one more on each end of the room it is revealed in (`rowRoom`'s reach).
    expect(cardR('d')).toBeCloseTo(rowEnd() - 3 * BLEED, 0)
  })
})
