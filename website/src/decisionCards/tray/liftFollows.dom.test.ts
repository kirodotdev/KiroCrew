import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RowMotion, type RowHost } from './rowMotion'
import { drawRowMask } from './rowFade'
import type { CardParts } from './trayMotion'

// The open card at rest grows or shrinks (its page shown or hidden, a font that loaded, an answer
// line that came) with no frame of the row's clock: the ring and shadow drawn over the row for it
// (`liftShadows`) must stand on the card's new box at once, never on the old one.

const OPEN = 'absolute inset-0 bg-card rounded-[14px] shadow-[0_0_0_1px_var(--border),0_14px_36px_rgba(0,0,0,.18)]'
const rect = (l: number, t: number, w: number, h: number) => ({ left: l, right: l + w, top: t, bottom: t + h, width: w, height: h, x: l, y: t, toJSON: () => ({}) }) as DOMRect
const num = (v: string, d: number) => (v ? parseFloat(v) : d)

function row(ids: string[], narrow: boolean): { host: RowHost; parts: Map<string, CardParts>; wrap: HTMLElement; face: { h: number } } {
  // The open face's own height (a phone's card stands on it): what its content lays out to.
  const face = { h: 300 }
  const wrap = document.createElement('div'), box = document.createElement('div')
  const tray = document.createElement('div'), strip = document.createElement('div'), content = document.createElement('div')
  wrap.dataset.rowWrap = ''
  box.style.setProperty('--mask-side', '48px')
  tray.appendChild(wrap); wrap.appendChild(box); box.appendChild(strip); strip.appendChild(content); document.body.appendChild(tray)
  const parts = new Map<string, CardParts>()
  ids.forEach(id => {
    const slot = document.createElement('div'), card = document.createElement('article')
    const small = document.createElement('button'), large = document.createElement('div'), cover = document.createElement('div')
    card.dataset.testid = 'decision-card'
    Object.defineProperty(large, 'offsetHeight', { get: () => face.h })
    cover.dataset.cardCover = ''
    cover.className = OPEN
    slot.style.width = '164px'
    slot.dataset.w = '164'
    card.append(cover, small, large); slot.appendChild(card); content.appendChild(slot)
    parts.set(id, { tray, strip, slot, card, small, large, rider: null, title: null })
  })
  // Every box drawn where its style puts it: a card from its own left, top, width and height.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this === box || this === tray || this === strip || this === content) return rect(0, 0, 1000, 800)
    const card = this.dataset.cardCover !== undefined ? this.parentElement as HTMLElement : this
    if (card.dataset.testid === 'decision-card') {
      const s = card.style
      return rect(num(s.left, 0), num(s.top, 700), num(s.width, 164), num(s.height, 60))
    }
    return rect(0, 700, num(this.style.width, 164), 60)
  })
  const host: RowHost = {
    tray, strip, content, gap: 10, narrow, reduced: false, w0: 164,
    order: ids.map(id => ({ id, parts: parts.get(id) as CardParts })),
    fresh: id => parts.get(id) ?? null,
    drawn: () => drawRowMask(box, strip, narrow),
  }
  return { host, parts, wrap, face }
}

/** The copy the shadow layer draws for *card*: the box its ring and shadow stand on. */
function shadowBox(wrap: HTMLElement, card: HTMLElement): { top: string; height: string; left: string; width: string } {
  const layer = wrap.querySelector<HTMLElement>(':scope > [data-lift-shadows]')
  const copies = [...(layer?.querySelectorAll<HTMLElement>(':scope > div > div > div') ?? [])]
  const c = copies.find(e => e.style.height === card.style.height && e.style.top === card.style.top) ?? copies[0]
  return { top: c?.style.top ?? '', height: c?.style.height ?? '', left: c?.style.left ?? '', width: c?.style.width ?? '' }
}
const boxOf = (card: HTMLElement) => ({ top: card.style.top, height: card.style.height, left: card.style.left, width: card.style.width })

beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }) })
const jsdomAnimate = HTMLElement.prototype.animate
beforeEach(() => { HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); document.body.replaceChildren(); HTMLElement.prototype.animate = jsdomAnimate })

describe('the shadow over the row follows an open card at rest', () => {
  for (const narrow of [false, true]) {
    it(`stands on the card's box after it opens, grows and shrinks (${narrow ? 'phone' : 'wide'})`, () => {
      const { host, parts, wrap, face } = row(['a', 'b', 'c'], narrow)
      const W = narrow ? 335 : 420
      const d = new RowMotion()
      d.go(host, { id: 'b', W, H: 300 })
      vi.advanceTimersByTime(1000)
      const card = (parts.get('b') as CardParts).card
      expect(card.style.position).toBe('absolute')
      expect(shadowBox(wrap, card)).toEqual(boxOf(card))
      const before = card.style.height
      // Its page shown: the card grows with no frame of the clock.
      face.h = 480
      d.still(host, 'b', W, 480)
      const grown = card.style.height
      expect(grown).not.toBe(before)
      expect(shadowBox(wrap, card)).toEqual(boxOf(card))
      // And hidden again.
      face.h = 300
      d.still(host, 'b', W, 300)
      expect(card.style.height).not.toBe(grown)
      expect(shadowBox(wrap, card)).toEqual(boxOf(card))
    })
  }

  it('follows a card a drop leaves where it stands', () => {
    const { host, parts, wrap } = row(['a', 'b'], false)
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(1000)
    const card = (parts.get('a') as CardParts).card
    d.still(host, 'a', 420, 360)
    d.drop('b')
    expect(shadowBox(wrap, card)).toEqual(boxOf(card))
  })
})
