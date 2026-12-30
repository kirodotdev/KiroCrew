import { afterEach, describe, expect, it, vi } from 'vitest'
import { EDGE_FADE_PX, ROW_BLEED_PX } from './constants'
import { drawRowMask, liftedCards, liftHoles, MASK_ABOVE, MASK_BELOW, MASK_SIDE, rowMask, rowMaskBox } from './rowFade'

afterEach(() => { vi.restoreAllMocks(); document.body.replaceChildren() })

describe('rowMask', () => {
  it('hides a cut end\'s bleed and fades the next EDGE_FADE_PX in, the row standing a bleed past the box\'s content', () => {
    const m = rowMask([])
    // The row's left edge is MASK_SIDE - ROW_BLEED_PX in from the box's; its bleed ends ROW_BLEED_PX further in.
    const a = MASK_SIDE - ROW_BLEED_PX + ROW_BLEED_PX
    expect(m.image).toBe(`linear-gradient(to right, color-mix(in srgb, black calc((1 - var(--tray-fade-l)) * 100%), transparent) ${a}px, black ${a + EDGE_FADE_PX}px, black calc(100% - ${a + EDGE_FADE_PX}px), color-mix(in srgb, black calc((1 - var(--tray-fade-r)) * 100%), transparent) calc(100% - ${a}px))`)
    expect(m.size).toBe('100% 100%')
    expect(m.position).toBe('0px 0px')
  })

  it('draws each lifted card through the fades down to its bottom, the fades kept under it and below it', () => {
    const m = rowMask([{ x: 10, w: 200, h: 300 }, { x: 300.5, w: 40, h: 120.25 }])
    expect(m.image.split('linear-gradient(').length - 1).toBe(3)
    expect(m.image).toMatch(/^linear-gradient\(black, black\), linear-gradient\(black, black\), linear-gradient\(to right/)
    expect(m.size).toBe('200.00px 300.00px, 40.00px 120.25px, 100% 100%')
    expect(m.position).toBe('10.00px 0px, 300.50px 0px, 0px 0px')
  })
})

describe('rowMaskBox', () => {
  it('reaches past the row by as far as a lifted card can stand, laid out as the row is and taking no taps', () => {
    const s = rowMaskBox({ l: true, r: false }, 400.2)
    expect(s['--tray-fade-l' as keyof typeof s]).toBe(1)
    expect(s['--tray-fade-r' as keyof typeof s]).toBe(0)
    expect(s.padding).toBe(`${401 + MASK_ABOVE}px ${MASK_SIDE}px ${MASK_BELOW}px`)
    expect(s.margin).toBe(`-${401 + MASK_ABOVE}px -${MASK_SIDE}px -${MASK_BELOW}px`)
    expect(s.pointerEvents).toBe('none')
  })

  it('reaches the page\'s width beside the row on a phone, and the fades are measured from that reach', () => {
    const s = rowMaskBox({ l: false, r: false }, 300, 390)
    expect(s.padding).toBe(`${300 + MASK_ABOVE}px 390px ${MASK_BELOW}px`)
    expect(s['--mask-side' as keyof typeof s]).toBe('390px')
    expect(rowMask([], 390).image).toContain(`var(--tray-fade-l)) * 100%), transparent) 390px, black ${390 + EDGE_FADE_PX}px`)
  })
})

describe('liftHoles', () => {
  const rect = (l: number, w: number) => ({ left: l, right: l + w, top: 0, bottom: 100, width: w, height: 100, x: l, y: 0, toJSON: () => ({}) }) as DOMRect
  /** Cards with their cover drawn at *l*, *w* wide, in a box *box* wide (their own box, as laid out for a motion). */
  function row(cards: { style: Partial<CSSStyleDeclaration>; l: number; w: number; box?: [number, number] }[]) {
    const box = document.createElement('div'), strip = document.createElement('div')
    box.appendChild(strip); document.body.appendChild(box)
    const at = new Map<Element, DOMRect>([[box, rect(100, 600)], [strip, rect(148, 504)]])
    for (const c of cards) {
      const card = document.createElement('article'), cover = document.createElement('div')
      card.dataset.testid = 'decision-card'; cover.dataset.cardCover = ''
      Object.assign(card.style, c.style)
      card.appendChild(cover); strip.appendChild(card)
      at.set(cover, rect(c.l, c.w))
      at.set(card, rect(...(c.box ?? [c.l, c.w])))
    }
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) { return at.get(this) ?? rect(0, 0) })
    return { box, strip }
  }

  it('is each card lifted above the row where its cover is drawn, cut where its own clip cuts it, from the box\'s left edge', () => {
    const { box, strip } = row([
      { style: { position: 'absolute', zIndex: '3' }, l: 300, w: 200 },
      // Closing past the right end: its own clip trims it at the end (`drawCard`), and so does its band.
      { style: { position: 'absolute', zIndex: '2', clipPath: 'inset(-20.00px 106.00px -50.00px 0.00px)' }, l: 600, w: 164, box: [600, 250] },
    ])
    expect(liftHoles(box.getBoundingClientRect(), liftedCards(strip))).toEqual([{ x: 499, w: 146, h: 101 }, { x: 199, w: 202, h: 101 }])
  })

  it('leaves under the fades on a wide page a resting card, a card a withdrawal narrows, and a lifted card not drawn', () => {
    const { strip } = row([
      { style: {}, l: 150, w: 164 },
      { style: { position: 'absolute', clipPath: 'inset(-60px 0px -20px -60px)' }, l: 150, w: 164 },
      { style: { position: 'absolute', zIndex: '2', visibility: 'hidden' }, l: 300, w: 164 },
      { style: { position: 'absolute', zIndex: '2', opacity: '0' }, l: 300, w: 164 },
    ])
    expect(liftedCards(strip)).toEqual([])
  })

  it('is written to the box\'s mask, prefixed and not, once per change', () => {
    const { box, strip } = row([{ style: { position: 'absolute', zIndex: '3' }, l: 300, w: 200 }])
    const set = vi.spyOn(box.style, 'setProperty')
    drawRowMask(box, strip)
    expect(box.style.getPropertyValue('mask-position')).toBe('199.00px 0px, 0px 0px')
    const n = set.mock.calls.length
    expect(set.mock.calls.map(c => c[0])).toEqual(expect.arrayContaining(['mask-image', '-webkit-mask-image', 'mask-size', '-webkit-mask-size']))
    drawRowMask(box, strip)
    expect(set.mock.calls.length).toBe(n)
  })

  it('is off on a phone while an open face stands in the row, written once, and back when the row rests', () => {
    const { box, strip } = row([{ style: {}, l: 90, w: 132 }, { style: { position: 'absolute', zIndex: '3' }, l: 130, w: 340 }])
    const mask = () => box.style.getPropertyValue('mask-image'), read = vi.mocked(HTMLElement.prototype.getBoundingClientRect)
    read.mockClear()
    drawRowMask(box, strip, true)
    expect(mask()).toBe('none')
    // It runs right after the row is written: reading a card's box there would lay the page out again.
    expect(read).not.toHaveBeenCalled()
    const set = vi.spyOn(box.style, 'setProperty')
    drawRowMask(box, strip, true)
    expect(set).not.toHaveBeenCalled()
    strip.querySelectorAll<HTMLElement>('[data-testid=decision-card]').forEach(c => { c.style.position = '' })
    drawRowMask(box, strip, true)
    expect(mask()).toMatch(/^linear-gradient\(to right/)
  })
})
