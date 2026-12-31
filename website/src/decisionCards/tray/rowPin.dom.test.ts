import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RowMotion, type RowHost } from './rowMotion'
import type { CardParts } from './trayMotion'
import { computerPace } from './pace'
import { scrollRow } from './rowPan'
import { SIDEBAR_MS } from '../../utils/sidebarMotion'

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
  // A slot and the gap after it: a withdrawn card's closes by its margin.
  const room = (e: HTMLElement) => parseFloat(e.style.width) + GAP + (parseFloat(e.style.marginRight) || 0)
  const total = () => Math.max(slots().reduce((s, e) => s + room(e), -GAP) + 2 * BLEED, parseFloat(content.style.minWidth) || 0)
  // A row that scrolls is capped to whole cards and one end fade, on the box round it (`DecisionTray`'s measure).
  const view = () => Math.min(total(), Math.min(CAP, AREA.r - AREA.l - 2 * SIDE) - FIXED, parseFloat(tray.style.maxWidth) || Infinity)
  const trayW = () => FIXED + view()
  const pin = () => { const m = tray.style.transform.match(/translateX\(([-\d.]+)px\)/); return m ? +m[1] : 0 }
  const trayL = () => AREA.l + SIDE + (AREA.r - AREA.l - 2 * SIDE - trayW()) / 2 + pin()
  let scroll = 0
  // What the row can be scrolled over: a slot moved to the right by its translate makes that longer.
  const reach = () => { let x = BLEED, r = total(); for (const e of slots()) { r = Math.max(r, x + parseFloat(e.style.width) + (parseFloat(e.style.translate) || 0)); x += room(e) } return r }
  // A row that got shorter is never scrolled past its end, as in the browser.
  Object.defineProperty(strip, 'scrollLeft', { configurable: true, get: () => (scroll = Math.max(0, Math.min(scroll, reach() - view()))), set: (v: number) => { scroll = Math.max(0, Math.min(v, reach() - view())) } })
  Object.defineProperty(strip, 'scrollWidth', { configurable: true, get: () => Math.max(reach(), view()) })
  Object.defineProperty(strip, 'clientWidth', { configurable: true, get: () => view() })
  Object.defineProperty(content, 'scrollWidth', { configurable: true, get: () => total() })
  const rect = (l: number, t: number, w: number, h: number) => ({ left: l, top: t, width: w, height: h, right: l + w, bottom: t + h, x: l, y: t, toJSON: () => ({}) }) as DOMRect
  const slotL = (e: HTMLElement) => {
    let x = trayL() + COUNT + BLEED - strip.scrollLeft
    for (const o of slots()) { if (o === e) break; x += room(o) }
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

describe('a card moves as the sidebar beside it does', () => {
  const FRAME = 1000 / 60, side = (ms: number) => computerPace(true).curve(ms / SIDEBAR_MS)
  /** The page's clock with *lost* ms a busy page took between two frames. */
  const busy = () => {
    const base = performance.now.bind(performance), page = { lost: 0 }
    vi.spyOn(performance, 'now').mockImplementation(() => base() + page.lost)
    return page
  }
  const open = () => {
    const { host, parts } = page(['a', 'b', 'c']), p = parts.get('a') as CardParts, d = new RowMotion()
    const far = () => (p.card.getBoundingClientRect().width - 164) / (420 - 164)
    return { d, host, p, far, frame: () => { vi.advanceTimersByTime(FRAME); return far() } }
  }

  it('what the press took is not taken from the way: the first frame shows one frame of it', () => {
    const clock = busy(), { d, host, frame } = open()
    d.go(host, { id: 'a', W: 420, H: 214 })
    clock.lost += 80
    expect(frame()).toBeCloseTo(side(FRAME), 1)
    expect(frame()).toBeCloseTo(side(2 * FRAME), 1)
  })

  it('goes on by one frame after a late one as it sets off, and by two at most later', () => {
    const clock = busy(), { d, host, frame } = open()
    d.go(host, { id: 'a', W: 420, H: 214 })
    frame()
    for (const n of [2, 3, 5]) { clock.lost += 100; expect(frame()).toBeCloseTo(side(n * FRAME), 1) }
  })

  it('sets off anew on the same curve when it is turned round on its way', () => {
    const { d, host, far, frame } = open()
    d.go(host, { id: 'a', W: 420, H: 214 })
    for (let i = 0; i < 3; i++) frame()
    const from = far()
    d.go(host, null)
    for (let i = 1; i < 8; i++) expect(frame()).toBeCloseTo(from * (1 - side(i * FRAME)), 1)
  })

  it('sets off as its first frame is drawn: laying the card out takes nothing from its way, nor from its words', () => {
    const clock = busy(), { d, host, p, far } = open()
    // Each card read as the press lays the page out takes the page a while.
    p.slot.getBoundingClientRect = function () { clock.lost += 40; return HTMLElement.prototype.getBoundingClientRect.call(this) }
    d.go(host, { id: 'a', W: 420, H: 214 })
    expect(far()).toBeCloseTo(0, 2)
    expect(+p.large!.style.opacity).toBeCloseTo(0, 2)
    expect(+p.small!.style.opacity).toBeCloseTo(1, 2)
  })

  it('what is drawn over the row follows each frame, and not the press before it: the page is read once less', () => {
    const { d, host, frame } = open(), drawn = vi.fn()
    d.go({ ...host, drawn }, { id: 'a', W: 420, H: 214 })
    expect(drawn).not.toHaveBeenCalled()
    frame()
    expect(drawn).toHaveBeenCalledTimes(1)
    // With reduced motion no frame follows, so it is drawn at once.
    d.stopAll()
    drawn.mockClear()
    d.go({ ...host, drawn, reduced: true }, null)
    expect(drawn).toHaveBeenCalled()
  })

  it('its words come and go with its size', () => {
    const { d, host, p, frame } = open()
    d.go(host, { id: 'a', W: 420, H: 214 })
    frame()
    for (let i = 0; i < 6; i++) { const way = frame(); expect(+p.large!.style.opacity).toBeCloseTo(way, 1) }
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

describe('a row that scrolls, capped to whole cards', () => {
  const ids = ['a', 'b', 'c', 'd', 'e', 'f'], OPEN = { W: 420, H: 214 }
  const row = () => {
    const q = page(ids), d = new RowMotion()
    q.host.tray.style.maxWidth = '730px'
    const lefts = () => ids.map(q.left)
    /** Every card's left edge in each frame until the motion has ended, from before it starts. */
    const run = (id: string | null, host = q.host) => {
      const out = [lefts()]
      d.go(host, id ? { id, ...OPEN } : null)
      out.push(lefts())
      for (let i = 0; i < 60 && d.busy; i++) { vi.advanceTimersByTime(16); out.push(lefts()) }
      expect(d.busy).toBe(false)
      return out
    }
    const ends = () => { const s = q.host.strip.getBoundingClientRect(); return { l: s.left + BLEED, r: s.right - BLEED } }
    /** The row scrolled to *x* by the person, and the open card laid out again, as the tray does. */
    const scroll = (id: string, x: number) => { scrollRow(q.host.strip, (q.parts.get(id) as CardParts).slot, x - q.host.strip.scrollLeft); d.still(q.host, id, OPEN.W, OPEN.H) }
    return { ...q, d, run, ends, scroll, lefts }
  }
  const steps = (xs: number[][], at: number) => xs[at].map((v, i) => Math.abs(v - xs.at(at - 1)![i]))

  // The film of 12-28: the row went left all the way, and on the frame after stood 16 px further right.
  it.each([['last', 'e', 'f'], ['first', 'b', 'a'], ['one in the middle', 'b', 'c'], ['last, from far', 'a', 'f']])('ends where it rests: a switch to the %s', (_n, from, to) => {
    const { run } = row()
    run(from)
    const xs = run(to), last = xs.length - 1
    expect(Math.max(...xs[last].map((v, i) => Math.abs(v - xs[last - 1][i])))).toBeLessThan(3)
  })

  it('ends where it rests: the last card opened from the row, and closed again', () => {
    const { run, host } = row()
    host.strip.scrollLeft = 1e4
    for (const to of ['f', null]) { const xs = run(to), last = xs.length - 1; expect(Math.max(...xs[last].map((v, i) => Math.abs(v - xs[last - 1][i])))).toBeLessThan(3) }
  })

  it('an open card goes with the row as it is scrolled, and stops at the row\u2019s end', () => {
    const { run, scroll, ends, left } = row()
    run('b')
    const b0 = left('b'), d0 = left('d')
    scroll('b', 60)
    expect(left('b')).toBeCloseTo(b0 - 60, 1)
    expect(left('d')).toBeCloseTo(d0 - 60, 1)
    scroll('b', 400)
    expect(left('b')).toBeCloseTo(ends().l, 1)
    expect(left('d')).toBeCloseTo(d0 - 400, 1)
    run('f')
    scroll('f', 0)
    expect(left('f') + OPEN.W).toBeCloseTo(ends().r, 1)
  })

  it.each([['closed', null], ['left for the card beside it', 'c'], ['left for the last one', 'f']])('scrolled off its place and then %s, no card jumps', (_n, to) => {
    const { run, scroll, parts, left } = row()
    run('b')
    scroll('b', 400)
    const xs = run(to as string | null)
    // What the press itself draws is where everything stood.
    expect(Math.max(...steps(xs, 1))).toBeLessThan(2)
    const most = Math.max(...xs.slice(1).map((_, i) => Math.max(...steps(xs, i + 1))))
    // No step is a card's whole way in one frame.
    expect(most).toBeLessThan(200)
    expect(Math.max(...steps(xs, xs.length - 1))).toBeLessThan(6)
    if (to === null) expect(left('b')).toBeCloseTo((parts.get('b') as CardParts).slot.getBoundingClientRect().left, 1)
  })

  it.each([['left end', 'c', 400], ['left end, the row at its own end', 'c', 1e4], ['right end', 'f', 0], ['right end, with little scrolled away', 'e', 60]])('a card withdrawn while the open one is held at the row\u2019s %s: no card jumps, then or once it has gone', (_n, id, x) => {
    const { host, parts, d, run, lefts, scroll, ends, left } = row()
    // The tray has room to move beside it, and does not take the card's end of the row with it.
    run(id)
    scroll(id, x)
    const held = left(id), xs = [lefts()], gone = vi.fn()
    d.withdraw(host, 'a', { ms: 220, last: false, done: gone })
    for (let i = 0; i < 40 && !gone.mock.calls.length; i++) { vi.advanceTimersByTime(16); xs.push(lefts()) }
    expect(gone).toHaveBeenCalled()
    ;(parts.get('a') as CardParts).slot.remove()
    host.order = host.order.filter(o => o.id !== 'a')
    d.still(host, id, OPEN.W, OPEN.H)
    xs.push(lefts())
    const at = ids.indexOf(id), open = xs.map(f => f[at])
    // The frame after the leave leaves every card that stays where it was.
    expect(Math.max(...steps(xs, xs.length - 1).slice(1))).toBeLessThan(1)
    expect(Math.max(...open.slice(1).map((v, i) => Math.abs(v - open[i])))).toBeLessThan(25)
    // It never stands past an end of the row.
    expect(left(id)).toBeGreaterThanOrEqual(ends().l - 0.1)
    expect(left(id) + OPEN.W).toBeLessThanOrEqual(ends().r + 0.1)
    if (id === 'c') expect(left(id)).toBeCloseTo(held, 1)
  })

  it('closes where the person has scrolled the row to, as far as the card then shows', () => {
    const { run, scroll, host } = row()
    run('b')
    scroll('b', 120)
    run(null)
    expect(host.strip.scrollLeft).toBeCloseTo(120, 0)
  })

  describe('in a switch every card on screen goes one way', () => {
    /** How far a value goes back on its own way: less than a px is a rounding. */
    const back = (v: number[]) => {
      let hi = v[0], lo = v[0], fall = 0, rise = 0
      for (const x of v) { hi = Math.max(hi, x); lo = Math.min(lo, x); fall = Math.max(fall, hi - x); rise = Math.max(rise, x - lo) }
      return Math.min(fall, rise)
    }
    /** Each switch of *way* in turn, each card *W* wide open: the edges that turned back, in any row it goes through. */
    const turns = (way: string, W: (id: string) => number = () => OPEN.W, x0 = 0) => {
      const { host, parts, d, ends } = row(), out: string[] = []
      host.strip.scrollLeft = x0
      const edges = () => ids.map(id => { const r = (parts.get(id) as CardParts).card.getBoundingClientRect(); return [r.left, r.right] })
      const go = (id: string) => {
        const xs = [edges()], seen = ids.map(() => false)
        d.go(host, { id, W: W(id), H: OPEN.H })
        for (let i = 0; i < 60 && d.busy; i++) {
          vi.advanceTimersByTime(16)
          const f = edges(), e = ends()
          xs.push(f)
          f.forEach(([l, r], j) => {
            seen[j] ||= r > e.l && l < e.r
            // A card larger than a small one is never cut by the row (R1), and every gap is the row's.
            if (r - l > 165 && (l < e.l - 1 || r > e.r + 1)) out.push(`${id}: ${ids[j]} cut at ${i}`)
            if (j && Math.abs(l - f[j - 1][1] - GAP) > 0.6) out.push(`${id}: gap before ${ids[j]} at ${i}`)
          })
        }
        expect(d.busy).toBe(false)
        ids.forEach((c, j) => [0, 1].forEach(k => { const v = back(xs.map(f => f[j][k])); if (seen[j] && v > 1) out.push(`${id}: ${c} ${k ? 'right' : 'left'} ${v.toFixed(1)}`) }))
      }
      go(way[0])
      out.length = 0
      for (const id of way.slice(1)) go(id)
      return out
    }

    it.each([['to the right, first to last', 'abcdef'], ['back to the left, last to first', 'fedcba'], ['to and fro in the middle', 'cdcbcded'], ['past a card', 'acecafdb']])('%s', (_n, way) => {
      expect(turns(way)).toEqual([])
    })

    it.each([['to the right', 'abcdef'], ['to the left', 'fedcba'], ['past a card', 'acecafdb']])('cards of different widths, %s', (_n, way) => {
      expect(turns(way, id => ({ a: 420, b: 335, c: 400, d: 300, e: 420, f: 360 })[id] as number)).toEqual([])
    })

    it.each([60, 150, 320])('from a row scrolled %i px first', x => {
      expect(turns('bcdcba', undefined, x)).toEqual([])
      expect(turns('dedcb', undefined, x)).toEqual([])
    })

    it.each([1, 2, 3, 4, 6])('a second switch %i frames into the first: no card jumps as it sets off or as it ends', n => {
      const jumps: string[] = []
      for (const from of ['a', 'e', 'f']) for (const via of ids) for (const to of ids) {
        if (from === via || via === to) continue
        const { d, run, host, lefts } = row()
        run(from)
        d.go(host, { id: via, ...OPEN })
        for (let i = 0; i < n; i++) vi.advanceTimersByTime(16)
        const xs = [lefts(), ...run(to).slice(1)]
        const first = Math.max(...steps(xs, 1)), last = Math.max(...steps(xs, xs.length - 1))
        // The longest way there is ends in a step of just over 3 px.
        if (first > 2 || last > 4) jumps.push(`${from}${via}${to} ${first.toFixed(0)} ${last.toFixed(0)}`)
        vi.restoreAllMocks()
        document.body.replaceChildren()
      }
      expect(jumps).toEqual([])
    })

    // No frame has shown the first of the two, however late the second comes.
    it.each([[1, 0], [3, 0], [6, 0], [3, 100]])('two more switches in one frame, %i frames into the first and %i ms apart: every card goes on from where it was drawn', (n, late) => {
      const clock = performance.now.bind(performance), jumps: string[] = []
      for (const from of ['a', 'f']) for (const via of ['c', 'e']) for (const next of ids) for (const to of ids) {
        if (next === via || to === next) continue
        const { d, run, host, lefts } = row()
        run(from)
        d.go(host, { id: via, ...OPEN })
        for (let i = 0; i < n; i++) vi.advanceTimersByTime(16)
        const xs = [lefts()]
        d.go(host, { id: next, ...OPEN })
        if (late) vi.spyOn(performance, 'now').mockImplementation(() => clock() + late)
        d.go(host, { id: to, ...OPEN })
        xs.push(lefts())
        const first = Math.max(...steps(xs, 1))
        if (first > 2) jumps.push(`${from}${via}${next}${to} ${first.toFixed(0)}`)
        d.stopAll()
        vi.restoreAllMocks()
        document.body.replaceChildren()
      }
      expect(jumps).toEqual([])
    })

    it.each([1, 2, 4])('a second switch or a close %i frames after a card is withdrawn in the first: none that stays jumps as it sets off', n => {
      const jumps: string[] = []
      for (const from of ['a', 'f']) for (const via of ['b', 'd', 'e']) for (const gone of ['a', 'c']) for (const to of ['b', 'f', null]) {
        if (via === to || gone === from) continue
        const { d, run, host, lefts } = row()
        run(from)
        d.go(host, { id: via, ...OPEN })
        vi.advanceTimersByTime(16)
        d.withdraw(host, gone, { ms: 220, last: false, done: () => {} })
        for (let i = 0; i < n; i++) vi.advanceTimersByTime(16)
        const was = lefts()
        d.go(host, to ? { id: to, ...OPEN } : null)
        const first = Math.max(...lefts().map((v, i) => (ids[i] === gone ? 0 : Math.abs(v - was[i]))))
        if (first > 2) jumps.push(`${from}${via} -${gone} ${to} ${first.toFixed(0)}`)
        d.stopAll()
        vi.restoreAllMocks()
        document.body.replaceChildren()
      }
      expect(jumps).toEqual([])
    })
  })
})
