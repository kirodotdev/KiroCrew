import { afterEach, describe, expect, it } from 'vitest'
import { drawCard, liftCard, type CardDraw, type CardFrame } from './cardFrame'
import { titleSize } from './rowMotion'
import { movingTitleWidth, type CardParts, type TitleBox } from './trayMotion'

// A 1280 px card's title (144 px at 12 px) going to a 16 px one-line heading whose line is 305 px
// in a 388 px box, as Chromium on Linux drew card 203305 of the switch run.
const a: TitleBox = { l: 10, t: 20, w: 144, fs: 12, lh: 14.4, first: 144, lines: 1 }
const b: TitleBox = { l: 16, t: 38, w: 388, fs: 16, lh: 20, first: 305, lines: 1 }

function parts(): CardParts {
  const card = document.createElement('article'), title = document.createElement('div')
  title.textContent = 'x'.repeat(40)
  card.appendChild(title)
  document.body.appendChild(card)
  return { tray: card, strip: card, slot: card, card, small: null, large: null, rider: null, title }
}
afterEach(() => { document.body.replaceChildren() })

/** The card's box for the motion, as `readCard` reads it on a page laid out at whole pixels. */
const frame = (title: CardFrame['title']): CardFrame => ({ pl: 0, pt: 0, bottom: 400, left: 0, W: 420, H: 300, radius: 14, shadows: null, title, later: false, color: '', dpr: 1 })

/** A frame of a card opening (or closing) whose box is *w* wide and *v* open, its content at scale *s*. */
function draw(p: CardParts, f: CardFrame, o: { w: number; v: number; s: number; content: number; opening: boolean }): void {
  const d: CardDraw = { l: 0, w: o.w, h: 96 + (300 - 96) * o.v, pl: 0, cutL: 0, cutR: 0, v: o.v, s: o.s, content: o.content, face: 1 - o.content, opening: o.opening, w0: 164, W: 420 }
  drawCard(p, f, d, [a, b])
}

const scaleOf = (el: HTMLElement) => Number(/scale\(([\d.]+)\)/.exec(el.style.transform)?.[1] ?? NaN)
/** How much of an opening title its clip leaves, in the title's own px (its whole box when it cuts nothing). */
const shownOf = (el: HTMLElement, box: number) => {
  const m = /^inset\(-4px ([\d.]+)px -4px 0px\)$/.exec(el.style.clipPath)
  return m ? box - Number(m[1]) : box
}
/** How much of a closing title its clip leaves, in its own px. */
const closingShown = (el: HTMLElement) => Number(/calc\(100% - ([\d.]+)px\)/.exec(el.style.clipPath)?.[1])

describe('an opening card\u2019s title is laid out once, as the heading is', () => {
  it('is set at the heading\u2019s own width and size on one line, never with an ellipsis, and only scaled while it moves', () => {
    const p = parts(), f = frame('heading')
    liftCard(p, f, true, 164, [a, b])
    const st = p.title!.style
    expect(parseFloat(st.width)).toBeCloseTo(b.w, 2)
    expect(st.fontSize).toBe('16px')
    expect(st.whiteSpace).toBe('nowrap')
    expect(st.textOverflow).toBe('clip')
  })

  // The switch-webkit-light-1280 run's card 0d2f0c: on the open's first frames the title was
  // still the small title (ellipsis, "Which headline for the ...") while the box had grown.
  it.each([0, 0.05, 0.1, 0.19, 0.2, 0.4, 0.6, 0.8, 0.95])('at k %s: its whole first line shows where the box leaves it room', k => {
    const p = parts(), f = frame('heading')
    liftCard(p, f, true, 164, [a, b])
    const F = 12 + 4 * k
    draw(p, f, { w: 420, v: k, s: F / 16, content: 1, opening: true })
    const sc = scaleOf(p.title!)
    expect(sc).toBeCloseTo(F / 16, 3)
    expect(p.title!.style.textOverflow).not.toBe('ellipsis')
    // Drawn at this size, the part the clip leaves holds the heading's whole first line.
    expect(shownOf(p.title!, b.w) * sc).toBeGreaterThanOrEqual((b.first * F) / b.fs)
  })

  it('a title wider than its box\u2019s room is cut there, at its own size, never drawn smaller to fit', () => {
    const p = parts(), f = frame('heading')
    liftCard(p, f, true, 164, [a, b])
    // The first frame of an open: the box a small card's, the title the small title's size.
    draw(p, f, { w: 164, v: 0, s: 0.39, content: 0.2, opening: true })
    const sc = scaleOf(p.title!)
    expect(sc).toBeCloseTo(12 / 16, 3)
    // Its room is the small title's: the box less the small card's padding, from the small title's place.
    expect(shownOf(p.title!, b.w) * sc).toBeCloseTo(a.w, 1)
  })

  it('stands on whole device pixels while it moves', () => {
    const p = parts(), f = { ...frame('heading'), dpr: 2 }
    liftCard(p, f, true, 164, [a, b])
    draw(p, f, { w: 300, v: 0.37, s: 0.7, content: 1, opening: true })
    const m = /^translate\(([-\d.]+)px, ([-\d.]+)px\)/.exec(p.title!.style.transform)
    expect(m).not.toBeNull()
    expect(Number(m![1]) * 2).toBeCloseTo(Math.round(Number(m![1]) * 2), 5)
  })
})

describe('a closing card\u2019s title', () => {
  it('is laid out at the small title\u2019s size on one line, and its last frame shows what the small title holds, at that size', () => {
    const p = parts(), f = frame('small')
    liftCard(p, f, false, 164, [a, b])
    expect(p.title!.style.fontSize).toBe('12px')
    expect(p.title!.style.whiteSpace).toBe('nowrap')
    draw(p, f, { w: 164, v: 0, s: 0.39, content: 0, opening: false })
    expect(scaleOf(p.title!)).toBeCloseTo(1, 4)
    expect(closingShown(p.title!)).toBeCloseTo(a.w, 2)
  })

  it('shows the heading\u2019s whole first line while the content shows, and the small title\u2019s box once it has gone', () => {
    const p = parts(), f = frame('small')
    liftCard(p, f, false, 164, [a, b])
    draw(p, f, { w: 420, v: 1, s: 1, content: 1, opening: false })
    // At the heading's size (a 12 px layout scaled 16 / 12): never less than its first line.
    expect(scaleOf(p.title!)).toBeCloseTo(16 / 12, 3)
    expect(closingShown(p.title!) * scaleOf(p.title!)).toBeCloseTo(Math.max(movingTitleWidth(a, b, 16, 1), b.first + 4), 1)
    draw(p, f, { w: 300, v: 0.53, s: 0.75, content: 0, opening: false })
    expect(closingShown(p.title!) * scaleOf(p.title!)).toBeCloseTo(a.w, 1)
  })
})

describe('the end of a small title that is cut', () => {
  const closing = (dots: boolean) => {
    const p = parts(), f = { ...frame('small'), dots }
    liftCard(p, f, false, 164, [a, b])
    return { st: p.title!.style, at: (v: number, content: number) => draw(p, f, { w: 164 + 256 * v, v, s: Math.max(0.39, v), content, opening: false }) }
  }
  // The film of 12-28: every letter showed until the frame after the motion, which put dots in place of the last ones.
  it('has its dots while the card is still on its way, and is not written again', () => {
    const { st, at } = closing(true)
    at(1, 1)
    expect(st.textOverflow).toBe('clip')
    at(0.6, 0)
    expect([st.textOverflow, st.width, st.clipPath]).toEqual(['ellipsis', '144px', ''])
    at(0, 0)
    expect([st.textOverflow, st.width, st.clipPath]).toEqual(['ellipsis', '144px', ''])
  })

  it('is as it was on a phone', () => {
    const { st, at } = closing(false)
    at(0, 0)
    expect(st.textOverflow).toBe('clip')
  })
})

describe('an opening card\u2019s title only grows', () => {
  // The one-chromium-light-390 run: a 12 px small title going to a 16 px heading, the content drawn
  // at the box's scale from 0.39, and shown from the open's first frames. f53 drew the small title at
  // 12 px, f54 drew it at about 9 px, and it grew from there.
  it('starts at the small title\u2019s size and never draws it smaller on any frame', () => {
    let was = 12
    for (let i = 0; i <= 20; i++) {
      const u = i / 20, s = 0.39 + 0.61 * u, show = Math.min(1, u * 4)
      const F = titleSize(true, 12, 16 * s, show)
      expect(F).toBeGreaterThanOrEqual(12)
      expect(F).toBeGreaterThanOrEqual(was - 1e-9)
      was = F
    }
    expect(titleSize(true, 12, 16, 1)).toBe(16)
  })

  it('a closing card\u2019s title keeps the heading\u2019s size while the content shows', () => {
    expect(titleSize(false, 12, 9, 1)).toBe(9)
    expect(titleSize(false, 12, 9, 0)).toBe(12)
  })

})
