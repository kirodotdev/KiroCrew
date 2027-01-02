import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cubicBezier } from 'framer-motion'
import { RowMotion, type RowHost } from './rowMotion'
import { drawRowMask } from './rowFade'
import { EASE_GROW } from './constants'
import type { Pace } from './pace'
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

/** The box *card*'s ring and shadow stand on: the copy the shadow layer draws or, on a phone, which has no such layer, the card's own cover, uncut. */
function shadowBox(wrap: HTMLElement, card: HTMLElement, phone = false): { top: string; height: string; left: string; width: string } {
  const layer = wrap.querySelector<HTMLElement>(':scope > [data-lift-shadows]')
  if (phone) {
    expect(layer).toBeNull()
    expect(card.querySelector<HTMLElement>('[data-card-cover]')?.style.clipPath).toBe('')
    return boxOf(card)
  }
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
      expect(shadowBox(wrap, card, narrow)).toEqual(boxOf(card))
      const before = card.style.height
      // Its page shown: the card grows with no frame of the clock.
      face.h = 480
      d.still(host, 'b', W, 480)
      const grown = card.style.height
      expect(grown).not.toBe(before)
      expect(shadowBox(wrap, card, narrow)).toEqual(boxOf(card))
      // And hidden again.
      face.h = 300
      d.still(host, 'b', W, 300)
      expect(card.style.height).not.toBe(grown)
      expect(shadowBox(wrap, card, narrow)).toEqual(boxOf(card))
    })
  }

  it('gives a phone\u2019s card opened with the tray the height its content took while the open still settled', () => {
    const { host, parts, face } = row(['a', 'b'], true)
    const d = new RowMotion()
    // Laid out open at once (`direct`), then the words over Send come: the row has a frame left to settle.
    face.h = 268
    d.go({ ...host, reduced: true }, { id: 'a', W: 335, H: 268 })
    expect(d.busy).toBe(true)
    face.h = 293
    d.still(host, 'a', 335, 293)
    vi.advanceTimersByTime(1000)
    expect((parts.get('a') as CardParts).card.style.height).toBe('293px')
  })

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

describe('an open card grows and shrinks on the row\'s clock as a keyboard goes and comes', () => {
  const PACE: Pace = { ms: 200, ease: EASE_GROW, curve: cubicBezier(...EASE_GROW) }
  const bottom = (card: HTMLElement) => parseFloat(card.style.top) + parseFloat(card.style.height)
  /** One card open at 300 px, and its boxes frame by frame. */
  const opened = (narrow: boolean, reduced = false) => {
    const r = row(['a', 'b', 'c'], narrow), d = new RowMotion(), host = { ...r.host, reduced }
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(1000)
    const card = (r.parts.get('b') as CardParts).card
    const frames = (n: number) => Array.from({ length: n }, () => {
      vi.advanceTimersToNextFrame()
      expect(shadowBox(r.wrap, card, narrow)).toEqual(boxOf(card))
      return { h: parseFloat(card.style.height), bottom: bottom(card) }
    })
    return { ...r, d, host, card, frames }
  }
  const grow = (o: ReturnType<typeof opened>, h: number) => { o.face.h = h; return o.d.stretch(o.host, 'b', h, PACE) }

  it.each([[false], [true]])('moves its top edge over several frames with its bottom edge and shadow in place (phone: %s)', narrow => {
    const o = opened(narrow), foot = bottom(o.card)
    grow(o, 600)
    const f = o.frames(20), mids = f.filter(x => x.h > 301 && x.h < 599)
    expect(mids.length).toBeGreaterThan(7)
    expect(f.every((x, i) => !i || x.h >= f[i - 1].h)).toBe(true)
    f.forEach(x => expect(Math.abs(x.bottom - foot)).toBeLessThan(0.05))
    expect(f[19].h).toBe(600)
    expect(o.d.busy).toBe(false)
  })

  it('goes back from where it is when the keyboard turns round half-way', () => {
    const o = opened(false)
    grow(o, 600)
    const mid = o.frames(5)[4].h
    expect(mid).toBeGreaterThan(350)
    expect(mid).toBeLessThan(590)
    grow(o, 300)
    const f = o.frames(20)
    expect(Math.abs(f[0].h - mid)).toBeLessThan(45)
    expect(f[19].h).toBe(300)
  })

  it('waits for a card still opening to land, then grows from its opened height', () => {
    const r = row(['a', 'b', 'c'], false), d = new RowMotion(), card = (r.parts.get('b') as CardParts).card
    d.go(r.host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(100)
    r.face.h = 600
    d.stretch(r.host, 'b', 600, PACE)
    const h = Array.from({ length: 40 }, () => { vi.advanceTimersToNextFrame(); return parseFloat(card.style.height) })
    expect(Math.max(...h.slice(1).map((x, i) => x - h[i]))).toBeLessThan(75)
    expect(h.filter(x => x > 301 && x < 599).length).toBeGreaterThan(7)
    expect(h[39]).toBe(600)
  })

  it('leaves its evidence where the owner scrolled it to, on every frame and after', () => {
    const o = opened(true), evidence = document.createElement('div')
    evidence.dataset.cardEvidence = ''
    evidence.append(document.createElement('div'))
    ;(o.parts.get('b') as CardParts).large?.append(evidence)
    evidence.scrollTop = 120
    grow(o, 200)
    for (let i = 0; i < 20; i++) { o.frames(1); expect(evidence.scrollTop).toBe(120) }
    expect(o.card.style.height).toBe('200px')
    expect(evidence.style.maxHeight).toBe('')
  })

  it('is there at once with reduced motion', () => {
    const o = opened(false, true)
    grow(o, 600)
    expect(o.card.style.height).toBe('600px')
    expect(shadowBox(o.wrap, o.card)).toEqual(boxOf(o.card))
  })

  describe('with a phone\u2019s keyboard under it', () => {
    const pace = { ms: 300, ease: [0, 0, 1, 1] as [number, number, number, number], curve: (u: number) => u }
    /** The open card's reply box, 71 px tall, on its way to *to*. */
    const reply = (o: ReturnType<typeof opened>, to: number) => {
      const el = document.createElement('div')
      el.dataset.cardFold = to ? 'open' : 'shut'
      ;(o.parts.get('b') as CardParts).large?.append(el)
      return { el, from: 71 - to, to }
    }
    /** How far each has gone, in every frame: the card, its reply box and the card beside it. */
    const shares = (o: ReturnType<typeof opened>, fold: { el: HTMLElement; from: number; to: number }, from: number, to: number) => {
      const beside = (o.parts.get('a') as CardParts).card
      return Array.from({ length: 24 }, () => { const f = o.frames(1)[0]; return { card: (f.h - from) / (to - from), beside: (parseFloat(beside.style.height) - from) / (to - from), fold: fold.el.style.maxHeight ? (parseFloat(fold.el.style.maxHeight) - fold.from) / (fold.to - fold.from) : 1 } })
    }

    it('takes its reply box and the cards beside it along, in every frame', () => {
      const o = opened(true), fold = reply(o, 0), letGo = vi.fn()
      fold.el.addEventListener('foldletgo', letGo)
      o.face.h = 500
      o.d.stretch(o.host, 'b', 500, pace, fold)
      const f = shares(o, fold, 300, 500)
      expect(f[0].beside).toBeLessThan(0.15)
      expect(f.filter(x => x.card > 0.01 && x.card < 0.99).length).toBeGreaterThan(12)
      f.forEach(x => { expect(x.beside).toBeCloseTo(x.card, 2); expect(x.fold).toBeCloseTo(x.card, 2) })
      expect(f[23]).toEqual({ card: 1, beside: 1, fold: 1 })
      expect(letGo).toHaveBeenCalledTimes(1)
    })

    it('goes to the height it has without its reply box when that shuts on the way, in one go', () => {
      const o = opened(true)
      o.face.h = 500
      o.d.stretch(o.host, 'b', 500, pace)
      const was = o.frames(5)[4].h, fold = reply(o, 0)
      o.d.refold('b', fold, () => 429)
      const h = [was, ...o.frames(24).map(f => f.h)]
      h.slice(1).forEach((x, i) => { expect(x).toBeGreaterThanOrEqual(h[i]); expect(x - h[i]).toBeLessThan(20) })
      expect(h[24]).toBe(429)
      // It is there when the way ends, not after it.
      expect(h.findIndex(x => x === 429)).toBeLessThan(16)
    })

    /** The open card's face with its evidence, on a way that is all gone by its middle: how each is drawn. */
    const stretched = (o: ReturnType<typeof opened>) => {
      const face = (o.parts.get('b') as CardParts).large as HTMLElement
      const evidence = document.createElement('div'), inner = document.createElement('div')
      evidence.dataset.cardEvidence = ''
      evidence.append(inner)
      face.append(evidence)
      o.face.h = 500
      o.d.stretch(o.host, 'b', 500, { ...pace, curve: u => Math.min(1, u * 2) })
      return () => [face.style.minHeight, evidence.style.maxHeight, inner.style.minHeight]
    }

    it('gives its face its own size back when its reply box opens or shuts at the end of the way', () => {
      const o = opened(true), drawn = stretched(o)
      o.frames(12)
      expect(drawn()[0]).not.toBe('')
      o.d.refold('b', reply(o, 0), () => 429)
      expect(drawn()).toEqual(['', '', ''])
    })

    it('gives its face its own size back when the page becomes a wide one on its way', () => {
      const o = opened(true), drawn = stretched(o)
      o.frames(3)
      expect(drawn()[0]).not.toBe('')
      o.d.still({ ...o.host, narrow: false }, 'b', 420, 300)
      expect(drawn()).toEqual(['', '', ''])
    })
  })

  it('lets go of the card when another motion takes it, and tells who waits', async () => {
    const o = opened(false), m = grow(o, 600)
    o.frames(5)
    o.d.go(o.host, null)
    await m.finished
    vi.advanceTimersByTime(1000)
    expect(o.card.style.height).toBe('')
    expect((o.parts.get('b') as CardParts).large?.style.minHeight).toBe('')
  })
})
