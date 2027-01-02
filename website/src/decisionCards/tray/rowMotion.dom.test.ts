import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { swipeCard, type SwipeRow } from './cardSwipe'
import { RowMotion, type RowHost } from './rowMotion'
import { rest, type CardParts } from './trayMotion'

// A row as `DecisionTray` draws it: the tray, its strip and the strip's content of slots, each
// slot holding one card with a small and a large face.
function row(ids: string[], narrow = false): { host: RowHost; parts: Map<string, CardParts> } {
  const tray = document.createElement('div'), strip = document.createElement('div'), content = document.createElement('div')
  tray.appendChild(strip); strip.appendChild(content); document.body.appendChild(tray)
  const parts = new Map<string, CardParts>()
  for (const id of ids) {
    const slot = document.createElement('div'), card = document.createElement('article')
    const small = document.createElement('button'), large = document.createElement('div')
    slot.style.width = '164px'
    slot.dataset.w = '164'
    card.append(small, large); slot.appendChild(card); content.appendChild(slot)
    parts.set(id, { tray, strip, slot, card, small, large, rider: null, title: null })
  }
  const host: RowHost = {
    tray, strip, content, gap: 10, narrow, reduced: false, w0: 164,
    order: ids.map(id => ({ id, parts: parts.get(id) as CardParts })),
    fresh: id => parts.get(id) ?? null,
  }
  return { host, parts }
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }) })
const jsdomAnimate = HTMLElement.prototype.animate
// jsdom has no Web Animations: the phone row's fade needs only a handle it can cancel.
beforeEach(() => { HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation) })
// A phone's width: a wider page shows two cards on each side of the open one.
const jsdomWidth = window.innerWidth
beforeEach(() => { window.innerWidth = 390 })
afterEach(() => { vi.useRealTimers(); document.body.replaceChildren(); HTMLElement.prototype.animate = jsdomAnimate; window.innerWidth = jsdomWidth })

describe('the row driver', () => {
  it('slides the tray back to its centre on a close with no card left to move', () => {
    const { host } = row(['a'])
    host.tray.dataset.pin = '128'
    host.tray.style.transform = 'translateX(128px)'
    new RowMotion().go(host, null)
    vi.advanceTimersByTime(80)
    const off = Number(host.tray.dataset.pin)
    expect(off).toBeGreaterThan(0)
    expect(off).toBeLessThan(128)
    vi.advanceTimersByTime(400)
    expect(host.tray.style.transform).toBe('')
  })

  it('stops only its own card: the card a switch opens goes on when the closing card is let go', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    const first = d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(50)
    first.stop()
    expect(d.busy).toBe(true)
  })

  it('moves the resting slots, never the row content, so a lifted card is never inside a transformed box', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd', 'e', 'f'])
    const d = new RowMotion()
    const seen: string[] = []
    d.go(host, { id: 'e', W: 420, H: 300 })
    for (let i = 0; i < 20; i++) {
      vi.advanceTimersByTime(16)
      expect(host.content.style.transform).toBe('')
      expect((parts.get('e') as CardParts).slot.style.translate).toBe('')
      seen.push((parts.get('a') as CardParts).slot.style.translate)
    }
    expect(seen.some(v => v !== '')).toBe(true)
    vi.advanceTimersByTime(400)
    for (const p of parts.values()) expect(p.slot.style.translate).toBe('')
  })

  it('ends a wide motion cleanly when the page crosses to a phone while it runs', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(30)
    const phone = { ...host, narrow: true }
    expect(() => { d.still(phone, 'a', 335, 300); vi.advanceTimersByTime(400) }).not.toThrow()
  })

  it('closes cleanly on a phone page while a switch begun on a wide page still runs', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(30)
    expect(() => { d.go({ ...host, narrow: true }, null); vi.advanceTimersByTime(400) }).not.toThrow()
    expect(d.busy).toBe(false)
  })

  it('reports the end of a motion a crossing took over only when the motion that took it over ends', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    const ended = vi.fn()
    d.go(host, { id: 'b', W: 420, H: 300 }, ended)
    vi.advanceTimersByTime(30)
    d.go({ ...host, narrow: true }, null)
    expect(ended).not.toHaveBeenCalled()
    vi.advanceTimersByTime(400)
    expect(ended).toHaveBeenCalledTimes(1)
  })

  it('says a card a close still moves is not back in its row yet', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, null)
    vi.advanceTimersByTime(50)
    expect(d.moves('a')).toBe(true)
    vi.advanceTimersByTime(400)
    expect(d.moves('a')).toBe(false)
  })

  it('runs one clock: a phone open that settles into its row of cards never starts a second', () => {
    const { host } = row(['a', 'b', 'c'], true)
    const d = new RowMotion()
    d.go(host, { id: 'b', W: 335, H: 300 })
    for (let i = 0; i < 40; i++) {
      vi.advanceTimersByTime(16)
      expect(vi.getTimerCount()).toBeLessThanOrEqual(1)
    }
  })

  // The recording of 12-26, on a screen 669 wide: the card jumped to the middle for a frame as its open ended.
  it('never draws a phone\'s opening card further than where it rests, in the frame its row is laid out too', () => {
    window.innerWidth = 669
    const { host, parts } = row(['a', 'b', 'c'], true)
    const d = new RowMotion(), a = (parts.get('a') as CardParts).card
    const at = () => parseFloat(a.style.left || '0') + parseFloat(/translate\(([-\d.]+)px/.exec(a.style.transform)?.[1] ?? '0')
    d.go(host, { id: 'a', W: 420, H: 300 })
    const seen: number[] = []
    for (let i = 0; i < 40; i++) { vi.advanceTimersByTime(16); if (d.drawsFace('a')) seen.push(at()) }
    expect(seen.length).toBeGreaterThan(5)
    // At the row's end it stands at that side, not in the middle (124.5).
    expect(new Set(seen)).toEqual(new Set([10]))
  })

  it('lays a card beside a phone\'s open one out again when its details make its face taller', () => {
    const { host, parts } = row(['a', 'b'], true)
    const d = new RowMotion(), b = parts.get('b') as CardParts
    let tall = 160
    Object.defineProperty(b.large, 'offsetHeight', { get: () => tall })
    d.go(host, { id: 'a', W: 335, H: 300 })
    vi.advanceTimersByTime(700)
    expect(b.card.style.height).toBe('160px')
    tall = 318
    d.refit(host)
    expect(b.card.style.height).toBe('318px')
    expect(b.card.style.opacity).toBe('')
  })

  it('keeps the question of an answered card gone when its row is laid out again', () => {
    const { host, parts } = row(['a', 'b'], true)
    const d = new RowMotion(), a = parts.get('a') as CardParts, face = a.large as HTMLElement
    d.go(host, { id: 'a', W: 335, H: 300 })
    vi.advanceTimersByTime(700)
    expect(parseFloat(face.style.opacity)).toBe(1)
    a.card.dataset.stage = 'done'
    face.style.opacity = '0'
    d.still(host, 'a', 335, 320)
    vi.advanceTimersByTime(400)
    expect(parseFloat(face.style.opacity)).toBe(0)
  })

  it('puts the phone cards back when the page crosses to a wide one with a card open', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const a = parts.get('a') as CardParts
    expect(a.card.style.position).toBe('absolute')
    d.still({ ...host, narrow: false }, 'b', 420, 300)
    expect(a.card.style.position).toBe('')
    expect(a.card.style.transform).toBe('')
    expect(d.drawsFace('a')).toBe(false)
  })

  it('lets a tap anywhere on a phone card beside the open one open it', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    new RowMotion().still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    for (const id of ['a', 'c']) {
      const s = (parts.get(id) as CardParts).small as HTMLElement
      expect(s.style.width).toBe('')
      expect(s.style.right).toBe('')
    }
  })
})

describe('a card back at rest', () => {
  it('keeps no clip the row drew on it while it moved', () => {
    const { parts } = row(['a'])
    const p = parts.get('a') as CardParts
    p.card.style.clipPath = 'inset(-20px 30px -20px 0px)'
    rest(p)
    expect(p.card.style.clipPath).toBe('')
  })
})

describe('a phone\'s open row as one', () => {
  const FRAME = 16
  const num = (s: string | undefined) => Number(s ?? 0)
  /** The left edge of *p*'s card as it is drawn, on its way (`cardFrame`) and in the row (scaled about its middle). */
  const edge = (p: CardParts) => {
    const { left, width, transform } = p.card.style, scale = num(/scale\(([\d.]+)\)/.exec(transform)?.[1] ?? '1')
    return parseFloat(left || '0') + num(/translateX?\(([-\d.]+)px/.exec(transform)?.[1]) + (parseFloat(width || '0') * (1 - scale)) / 2
  }
  const beside = (p: CardParts) => num(p.card.style.getPropertyValue('--beside') || '0')
  const shows = (p: CardParts) => parseFloat(p.card.style.opacity || '1')
  const opened = (id = 'b') => {
    const r = row(['a', 'b', 'c'], true), d = new RowMotion()
    d.still(r.host, id, 335, 300)
    vi.advanceTimersByTime(400)
    return { ...r, d, of: (k: string) => r.parts.get(k) as CardParts }
  }

  // The recording of 12-27: the card beside came in one frame once the open had ended.
  it('has the card beside come with the opening one from its first frame, and none of them jumps as the open ends', () => {
    const { host, parts } = row(['a', 'b'], true), d = new RowMotion()
    const a = parts.get('a') as CardParts, b = parts.get('b') as CardParts
    b.card.style.opacity = '0'
    d.go(host, { id: 'a', W: 335, H: 300 })
    expect([d.moves('a'), d.moves('b')]).toEqual([true, true])
    const seen: { a: number; b: number; o: number; far: number }[] = []
    while (d.moves('b')) { vi.advanceTimersByTime(FRAME); seen.push({ a: edge(a), b: edge(b), o: shows(b), far: beside(b) }) }
    expect(d.moves('a')).toBe(false)
    expect(seen.length).toBeGreaterThan(8)
    const half = seen[Math.floor(seen.length / 2)], [last, end] = seen.slice(-2)
    expect(half.o).toBeGreaterThan(0)
    expect(half.o).toBeLessThan(1)
    expect(Math.abs(end.b - last.b)).toBeLessThan(3)
    expect(Math.abs(end.a - last.a)).toBeLessThan(3)
    expect(end.o - last.o).toBeLessThan(0.05)
    expect(end).toMatchObject({ o: 1, far: 1 })
  })

  it('takes the card beside back with the closing one', () => {
    const { host, d, of } = opened()
    d.go(host, null)
    vi.advanceTimersByTime(FRAME)
    expect(['a', 'b', 'c'].map(k => d.moves(k))).toEqual([true, true, true])
    vi.advanceTimersByTime(60)
    expect(beside(of('c'))).toBeLessThan(1)
    vi.advanceTimersByTime(400)
    expect(['a', 'b', 'c'].map(k => d.moves(k) || of(k).card.style.position === 'absolute')).toEqual([false, false, false])
  })

  // The owner, 12-27: from card to card as the sidebar goes, let go at any time, all the way to its end.
  it.each([['a key or a press', () => 0], ['a finger that let go', (d: RowMotion, host: RowHost) => { d.grab(host); for (let i = 1; i <= 6; i++) { d.pull(host, -20 * i); vi.advanceTimersByTime(FRAME) } return 1 }]])('goes on the drawer\'s curve at %s, dims by where it is, and nothing of it changes once it is there', (_, first) => {
    const { host, d, of } = opened('a')
    first(d, host)
    const from = edge(of('b')), at: number[] = []
    d.go(host, { id: 'b', W: 335, H: 300 })
    for (let t = 0; t < 400; t += FRAME) { at.push(edge(of('b'))); expect(beside(of('a')) + beside(of('b'))).toBeCloseTo(1, 1); vi.advanceTimersByTime(FRAME) }
    const end = at.at(-1) as number, gone = at.map(x => (from - x) / (from - end))
    expect(from - end).toBeGreaterThan(100)
    // Nine tenths of the way by 130 ms, then a soft end.
    expect(gone[Math.ceil(130 / FRAME)]).toBeGreaterThan(0.9)
    expect(gone[10]).toBeLessThan(0.998)
    expect(d.busy).toBe(false)
    const look = () => ['a', 'b', 'c'].map(k => of(k).card.style.cssText), there = look()
    vi.advanceTimersByTime(600)
    expect(look()).toEqual(there)
  })

  describe('let go by a finger', () => {
    /** A finger on the open card *id*: its moves as [px, ms] steps, then how it ends. Where card *b* is drawn on every frame of it and after. */
    const finger = (id = 'a') => {
      const r = opened(id), row = ['a', 'b', 'c'], went: string[] = []
      let open = id
      for (const k of row) r.of(k).card.dataset.testid = 'decision-card'
      const way = (w: number) => row[row.indexOf(open) + w]
      const swipe: SwipeRow = {
        driver: r.d, host: () => r.host, has: w => way(w) !== undefined, back: () => { went.push('back') },
        go: w => { open = way(w); went.push(open); r.d.go(r.host, { id: open, W: 335, H: 300 }) },
      }
      const ev = (type: string, x: number) => Object.defineProperty(Object.assign(new MouseEvent(type, { clientX: x, clientY: 0, bubbles: true }), { pointerId: 1, isPrimary: true, pointerType: 'touch' }), 'timeStamp', { value: performance.now() }) as unknown as PointerEvent
      const x = () => edge(r.of('b'))
      const drag = (steps: number[], end: 'pointerup' | 'pointercancel' = 'pointerup') => {
        const target = r.of(open).card, held: number[] = []
        let at = 200
        target.addEventListener('pointerdown', e => swipeCard(e as PointerEvent, swipe), { once: true })
        target.dispatchEvent(ev('pointerdown', at))
        for (const s of steps) { vi.advanceTimersByTime(FRAME); at += s; window.dispatchEvent(ev('pointermove', at)); held.push(x()) }
        window.dispatchEvent(ev(end, at))
        return held
      }
      const after = (ms: number) => { const xs = [x()]; for (let t = 0; t < ms; t += FRAME) { vi.advanceTimersByTime(FRAME); xs.push(x()) } return xs }
      return { ...r, went, drag, after, open: () => open }
    }
    /** From where it was let go it only goes towards its end, and is there. */
    const oneWay = (xs: number[]) => {
      const to = Math.sign((xs.at(-1) as number) - xs[0])
      xs.forEach((x, i) => { if (i) expect((x - xs[i - 1]) * to).toBeGreaterThanOrEqual(-0.02) })
    }
    const places = () => { const { of, d, host } = opened('a'), a = edge(of('b')); d.go(host, { id: 'b', W: 335, H: 300 }); vi.advanceTimersByTime(600); return { a, b: edge(of('b')) } }

    it('throws the row to the next card from a short flick, on from the finger\'s speed', () => {
      const p = places(), f = finger()
      const held = f.drag([-10, -16, -16]), xs = f.after(400), last = held[1] - held[2]
      expect(f.went).toEqual(['b'])
      expect(xs[0]).toBeCloseTo(held[2], 1)
      oneWay(xs)
      expect(xs.at(-1)).toBeCloseTo(p.b, 1)
      // No stop and no jerk as it lets go: the first frame goes on at about the finger's own.
      expect(xs[0] - xs[1]).toBeGreaterThan(last)
      expect(xs[0] - xs[1]).toBeLessThan(2 * last)
    })

    it.each([
      ['goes on to the next card past the line', [-10, ...Array.from({ length: 24 }, () => -5)], 'b'],
      ['goes back before it', [-10, ...Array.from({ length: 12 }, () => -4)], 'back'],
    ] as const)('%s, however slowly it was pulled', (_, steps, end) => {
      const p = places(), f = finger()
      const held = f.drag([...steps]), xs = f.after(400)
      expect(f.went).toEqual([end])
      expect(xs[0]).toBeCloseTo(held.at(-1) as number, 1)
      oneWay(xs)
      expect(xs.at(-1)).toBeCloseTo(end === 'b' ? p.b : p.a, 1)
      expect(Math.abs(xs[1] - xs[0])).toBeGreaterThan(1)
      expect(Math.abs(xs[1] - xs[0])).toBeLessThan(30)
    })

    it('comes to a card\'s place when the browser takes the finger away', () => {
      const p = places(), f = finger()
      f.drag([-10, -40, -40, -40], 'pointercancel')
      const xs = f.after(400)
      expect(f.went).toEqual(['back'])
      oneWay(xs)
      expect(xs.at(-1)).toBeCloseTo(p.a, 1)
      expect(f.d.busy).toBe(false)
    })

    it('comes back from past the last card', () => {
      const f = finger('c'), was = edge(f.of('b'))
      f.drag([-10, -30, -30])
      const xs = f.after(400)
      expect(f.went).toEqual(['back'])
      oneWay(xs)
      expect(xs.at(-1)).toBeCloseTo(was, 1)
    })

    it('is taken by the next swipe in the soft end of the last one, and goes on from there', () => {
      const f = finger()
      f.drag([-10, -16, -16])
      const tail = f.after(140)
      expect(f.d.busy).toBe(true)
      const held = f.drag([-10, -16, -16])
      expect(Math.abs(held[0] - (tail.at(-1) as number))).toBeLessThan(8)
      const xs = f.after(400)
      expect(f.went).toEqual(['b', 'c'])
      expect(xs[0]).toBeCloseTo(held[2], 1)
      oneWay(xs)
      expect(f.d.busy).toBe(false)
      expect(beside(f.of('c'))).toBe(0)
    })

    it('takes a press and a new height in its soft end, and neither stops it nor sets it off again', () => {
      const f = finger()
      f.drag([-10, -16, -16])
      f.after(60)
      expect(f.d.nearly).toBe(false)
      const before = f.after(80)
      expect([f.d.busy, f.d.nearly]).toEqual([true, true])
      Object.defineProperty(f.of('b').large, 'offsetHeight', { configurable: true, value: 340 })
      f.d.still(f.host, 'b', 335, 340)
      expect(f.of('b').card.style.height).toBe('340px')
      const xs = f.after(300)
      expect(xs[0]).toBeCloseTo(before.at(-1) as number, 1)
      oneWay([...before, ...xs])
      expect(f.d.busy).toBe(false)
    })

    it('stands there at once with reduced motion', () => {
      const p = places(), f = finger()
      f.host.reduced = true
      f.drag([-10, -16, -16])
      expect(edge(f.of('b'))).toBeCloseTo(p.b, 1)
    })
  })

  it('can be taken again in the middle of its way, from where it is drawn', () => {
    const { host, d, of } = opened('a')
    d.go(host, { id: 'b', W: 335, H: 300 })
    // Whole frames, so it is drawn where it is now.
    vi.advanceTimersByTime(4 * FRAME)
    const was = edge(of('b'))
    expect(d.grab(host)).toBe(true)
    expect(Math.abs(edge(of('b')) - was)).toBeLessThan(1)
    vi.advanceTimersByTime(200)
    expect(Math.abs(edge(of('b')) - was)).toBeLessThan(1)
  })
})

// The recording of 12-27, after a send: the card on the left went as the answered one took off, and faded in once its flight had ended.
describe('a phone\'s row as an answered card flies off', () => {
  const FRAME = 16
  const mid = (p: CardParts) => {
    const { left, width, transform } = p.card.style
    return parseFloat(left) + parseFloat(width) / 2 + Number(/translateX?\(([-\d.]+)px/.exec(transform)?.[1] ?? 0)
  }
  const beside = (p: CardParts) => Number(p.card.style.getPropertyValue('--beside') || 0)
  const drawn = (p: CardParts) => p.card.style.position === 'absolute' && parseFloat(p.card.style.opacity || '1') === 1
  /** *ids* with *id* open, answered and gone, *next* opened in its place: every card on every frame, the answered card's element leaving at the flight's end. */
  const sent = (ids: string[], id: string, next: string, { width = 669, reduced = false } = {}) => {
    window.innerWidth = width
    const r = row(ids, true), d = new RowMotion(), of = (k: string) => r.parts.get(k) as CardParts
    const host = { ...r.host, reduced }, W = width === 390 ? 335 : 420
    d.still(host, id, W, 300)
    vi.advanceTimersByTime(400)
    const rest = ids.filter(k => k !== id), look = () => new Map(rest.map(k => [k, { x: mid(of(k)), far: beside(of(k)), on: drawn(of(k)) }]))
    const seen = [look()]
    d.flies(id)
    d.go(host, { id: next, W, H: 300 })
    for (let t = 0; t < 520; t += FRAME) { seen.push(look()); vi.advanceTimersByTime(FRAME) }
    d.still({ ...host, order: host.order.filter(o => o.id !== id) }, next, W, 300)
    for (let t = 0; t < 400; t += FRAME) { seen.push(look()); vi.advanceTimersByTime(FRAME) }
    return seen
  }
  type Seen = ReturnType<typeof sent>
  const never = (seen: Seen, k: string) => seen.filter(f => !f.get(k)?.on).length
  const x = (f: Seen[number], k: string) => f.get(k)?.x ?? 0

  for (const width of [669, 390]) {
    it(`keeps the card on the left drawn on every frame, ${width} wide, and brings the next ones in with it on one curve`, () => {
      const seen = sent(['a', 'b', 'c', 'd'], 'b', 'c', { width }), first = seen[1], end = seen.at(-1) as Seen[number]
      expect([never(seen, 'a'), never(seen, 'c'), never(seen.slice(1), 'd')]).toEqual([0, 0, 0])
      // Each stands where it stood on the first frame, and has arrived by the time a switch takes.
      expect(x(first, 'a')).toBeCloseTo(x(seen[0], 'a'), 1)
      expect(x(first, 'c')).toBeCloseTo(x(seen[0], 'c'), 1)
      const share = (f: Seen[number], k: string) => (x(f, k) - x(first, k)) / (x(end, k) - x(first, k))
      for (const [i, f] of seen.slice(1).entries()) {
        expect(share(f, 'd')).toBeCloseTo(share(f, 'c'), 2)
        if (i * FRAME > 200) expect(share(f, 'c')).toBeCloseTo(1, 3)
        // The left card goes straight to its new place and stays dimmed: it is still beside the open one.
        expect(f.get('a')?.far).toBe(1)
        expect(Math.abs(x(f, 'a') - x(first, 'a') - (x(end, 'a') - x(first, 'a')) * share(f, 'c'))).toBeLessThan(0.6)
      }
    })
  }

  it('leaves no gap when the first or the last card is the one sent', () => {
    for (const [ids, id, next, other] of [[['a', 'b', 'c'], 'a', 'b', 'c'], [['a', 'b', 'c'], 'c', 'b', 'a'], [['a', 'b'], 'b', 'a', 'a']] as const) {
      const seen = sent([...ids], id, next)
      expect([never(seen, next), never(seen.slice(1), other)]).toEqual([0, 0])
      document.body.replaceChildren()
    }
  })

  it('goes on from where every card is drawn when a second card is sent on the way', () => {
    window.innerWidth = 669
    const { host, parts } = row(['a', 'b', 'c', 'd'], true), d = new RowMotion(), of = (k: string) => parts.get(k) as CardParts
    d.still(host, 'b', 420, 300)
    vi.advanceTimersByTime(400)
    d.flies('b'); d.go(host, { id: 'c', W: 420, H: 300 })
    vi.advanceTimersByTime(4 * FRAME)
    const was = ['a', 'd'].map(k => mid(of(k)))
    d.flies('c'); d.go(host, { id: 'd', W: 420, H: 300 })
    for (const [i, k] of ['a', 'd'].entries()) expect(Math.abs(mid(of(k)) - was[i])).toBeLessThan(2)
    for (let t = 0; t < 600; t += FRAME) { expect([drawn(of('a')), drawn(of('d'))]).toEqual([true, true]); vi.advanceTimersByTime(FRAME) }
    expect([beside(of('a')), beside(of('d'))]).toEqual([1, 0])
  })

  it('never jumps most of its way when a frame comes late, as the next card is built and painted', () => {
    window.innerWidth = 390
    const { host, parts } = row(['a', 'b', 'c'], true), d = new RowMotion(), of = (k: string) => parts.get(k) as CardParts
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockReturnValue(1), at = [mid(of('c'))]
    d.flies('b'); d.go(host, { id: 'c', W: 335, H: 300 })
    // The page draws a frame every 150 ms only: nearly the whole slide's time.
    for (let i = 0; i < 10; i++) {
      vi.advanceTimersByTime(150)
      raf.mock.calls.at(-1)?.[0](performance.now())
      at.push(mid(of('c')))
    }
    raf.mockRestore()
    const way = at[10] - at[0], share = at.slice(1).map((v, i) => (v - at[i]) / way)
    expect(Math.abs(way)).toBeGreaterThan(100)
    expect(Math.max(...share)).toBeLessThan(0.35)
    // It arrives, in more frames than one.
    expect(at[8]).toBeCloseTo(at[10], 1)
  })

  it('stands in its new place at once with reduced motion', () => {
    const seen = sent(['a', 'b', 'c'], 'b', 'c', { reduced: true })
    expect(never(seen, 'a')).toBe(0)
    expect(x(seen[1], 'c')).toBeCloseTo(x(seen.at(-1) as Seen[number], 'c'), 1)
  })
})

describe('a phone card beside the open one, withdrawn', () => {
  it('keeps its place while its frame narrows towards the open card, its edge beside it still, so no other card moves into it', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const a = parts.get('a') as CardParts, c = parts.get('c') as CardParts
    // The drawn left edge (the one beside the open card), from its box, its translate, scale and origin.
    const inner = (p: CardParts) => {
      const l = parseFloat(p.card.style.left) + Number(/translate\(([-\d.]+)px/.exec(p.card.style.transform)?.[1] ?? 0), w = parseFloat(p.card.style.width)
      const s = Number(/scale\(([\d.]+)\)/.exec(p.card.style.transform)?.[1] ?? 1)
      const ox = p.card.style.transformOrigin.startsWith('0%') ? 0 : p.card.style.transformOrigin.startsWith('100%') ? 1 : 0.5
      return l + w * ox * (1 - s)
    }
    const c0 = inner(c), w0 = parseFloat(c.card.style.width)
    const done = vi.fn()
    d.withdraw(host, 'c', { ms: 220, last: false, done })
    vi.advanceTimersByTime(110)
    expect(inner(c)).toBeCloseTo(c0, 1)
    expect(parseFloat(c.card.style.width)).toBeLessThan(w0)
    expect(parseFloat(c.card.style.width)).toBeGreaterThan(0)
    // the card after it is not drawn into its place while it leaves
    expect(d.drawsFace('d')).toBe(false)
    // drawn at the side's scale, moved there by a transform only
    expect(a.card.style.transform).toMatch(/^translate\([-\d.]+px, 0px\) scale\(0\.9400\)$/)
    expect(done).not.toHaveBeenCalled()
    vi.advanceTimersByTime(300)
    expect(d.drawsFace('c')).toBe(false)
    expect(c.card.style.opacity).toBe('0')
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('keeps a withdrawn left card\'s avatar where it was, cut only by the frame\'s moving edge', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    const a = parts.get('a') as CardParts
    a.rider = document.createElement('div')
    a.card.appendChild(a.rider)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    d.withdraw(host, 'a', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(110)
    expect(a.rider.style.translate).not.toBe('')
    expect(a.rider.style.translate).toBe((a.small as HTMLElement).style.translate)
    // the left (moving) edge cuts; the top overhang and the still right edge do not
    expect(a.card.style.clipPath).toMatch(/^inset\(-60px -60px -20px 0px\)$/)
  })

  it('keeps a withdrawn card\'s own fade when the open card closes during its leave', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const c = (parts.get('c') as CardParts).card
    d.withdraw(host, 'c', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(30)
    d.go(host, null)
    vi.advanceTimersByTime(90)
    // inside the 220 ms leave: still drawn, fading
    expect(parseFloat(c.style.opacity || '1')).toBeGreaterThan(0)
  })

  it('has the next card fade in beside the open one on the frame it has gone, with no row change needed', () => {
    const { host } = row(['a', 'b', 'c', 'd'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    d.withdraw(host, 'c', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(240)
    expect(d.drawsFace('d')).toBe(true)
  })
})

describe('a withdrawn card on the row\'s one clock', () => {
  it('lands the open card it took away in its small card first, then leaves, and says so once', () => {
    const { host, parts } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    const done = vi.fn()
    // the tray withdraws the open card, then its open effect closes it
    d.withdraw(host, 'a', { ms: 220, last: false, done })
    d.go(host, null)
    vi.advanceTimersByTime(100)
    const a = parts.get('a') as CardParts
    expect(d.moves('a')).toBe(true)
    expect(a.slot.style.marginRight).toBe('')
    expect(a.card.dataset.leaving).toBeUndefined()
    vi.advanceTimersByTime(200)
    expect(d.moves('a')).toBe(false)
    expect(d.leaving('a')).toBe(true)
    vi.advanceTimersByTime(300)
    expect(done).toHaveBeenCalledTimes(1)
    expect(parseFloat(a.slot.style.marginRight)).toBe(-10)
  })

  // The owner, 12-27: going to the next card is to be quicker, and nothing of it may change once it is there.
  it('has a switch on a wide page done within 150 ms, for good', () => {
    const { host, parts } = row(['a', 'b', 'c']), d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(150 + 2 * 16)
    expect(d.busy).toBe(false)
    const look = () => [...parts.values()].map(p => p.card.style.cssText + p.slot.style.cssText), there = look()
    vi.advanceTimersByTime(600)
    expect(look()).toEqual(there)
  })

  it('waits for a switch to land the card it closes before that card leaves', () => {
    const { host, parts } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(100)
    const done = vi.fn()
    d.withdraw(host, 'a', { ms: 220, last: false, done })
    vi.advanceTimersByTime(50)
    const a = parts.get('a') as CardParts
    expect(d.moves('a')).toBe(true)
    expect(a.card.dataset.leaving).toBeUndefined()
    vi.advanceTimersByTime(600)
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('ends a leave at once, told once, when the page crosses the phone breakpoint', () => {
    // jsdom has no Web Animations: the phone row's fade needs only a handle it can cancel.
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
    const { host, parts } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    const done = vi.fn()
    d.withdraw(host, 'b', { ms: 220, last: false, done })
    vi.advanceTimersByTime(80)
    expect(done).not.toHaveBeenCalled()
    expect(() => { d.still({ ...host, narrow: true }, 'a', 335, 300); vi.advanceTimersByTime(400) }).not.toThrow()
    expect(done).toHaveBeenCalledTimes(1)
    expect((parts.get('b') as CardParts).card.style.opacity).toBe('0.000')
  })

  it('tells the tray the card has gone on its last frame, not on a timer of its own', () => {
    const { host, parts } = row(['a', 'b'])
    const b = parts.get('b') as CardParts
    b.slot.getBoundingClientRect = () => ({ left: 174, right: 338, width: 164, top: 0, bottom: 100, height: 100, x: 174, y: 0, toJSON: () => ({}) }) as DOMRect
    const d = new RowMotion()
    const done = vi.fn(() => { expect(parseFloat(b.slot.style.width)).toBe(0) })
    d.withdraw(host, 'b', { ms: 220, last: false, done })
    vi.advanceTimersByTime(200)
    expect(parseFloat(b.slot.style.width)).toBeGreaterThan(0)
    expect(done).not.toHaveBeenCalled()
    vi.advanceTimersByTime(60)
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('lets the last card leave from where it stands, never scaled, as the tray sinks', () => {
    const { host, parts } = row(['a'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    const a = parts.get('a') as CardParts
    const done = vi.fn()
    d.withdraw(host, 'a', { ms: 220, last: true, done })
    d.go(host, null)
    vi.advanceTimersByTime(100)
    expect(a.card.style.transform).not.toMatch(/scale/)
    expect(Number(host.tray.style.opacity)).toBeLessThan(1)
    vi.advanceTimersByTime(300)
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('ends a leave when the page crosses the phone breakpoint with no card open', () => {
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
    const { host } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    const done = vi.fn()
    d.withdraw(host, 'b', { ms: 220, last: false, done })
    vi.advanceTimersByTime(80)
    d.setHost({ ...host, narrow: true })
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('lets go of the open card it holds once that card closes, so the close puts it back in its row', () => {
    const { host, parts } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    const a = parts.get('a') as CardParts
    expect(a.card.style.position).toBe('absolute')
    // A leave that outlasts the close, so frames of it fall after the close has put the card back.
    d.withdraw(host, 'b', { ms: 400, last: false, done: () => {} })
    vi.advanceTimersByTime(20)
    d.go(host, null)
    vi.advanceTimersByTime(300)
    expect(a.card.style.position).toBe('')
    vi.advanceTimersByTime(300)
    expect(a.card.style.position).toBe('')
  })

  it('hands a withdrawn card from its own close to its leave however many switches follow', () => {
    const { host } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    const done = vi.fn(() => { expect(d.moves('a')).toBe(false) })
    d.withdraw(host, 'a', { ms: 220, last: false, done })
    d.go(host, { id: 'b', W: 420, H: 300 })
    for (let i = 0; i < 8; i++) { vi.advanceTimersByTime(100); d.go(host, { id: i % 2 ? 'b' : 'c', W: 420, H: 300 }) }
    vi.advanceTimersByTime(1500)
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('fills each side of a phone\'s open card only when that side\'s withdrawn card has gone', () => {
    const { host } = row(['a', 'b', 'c', 'd', 'e'], true)
    const d = new RowMotion()
    d.still(host, 'c', 335, 300)
    vi.advanceTimersByTime(400)
    d.withdraw(host, 'b', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(100)
    d.withdraw(host, 'd', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(140)
    expect(d.drawsFace('a')).toBe(true)
    expect(d.drawsFace('e')).toBe(false)
    vi.advanceTimersByTime(120)
    expect(d.drawsFace('e')).toBe(true)
  })

  it('settles a phone open with reduced motion: the clock stops', () => {
    const { host } = row(['a', 'b', 'c'], true)
    const d = new RowMotion()
    d.go({ ...host, reduced: true }, { id: 'b', W: 335, H: 300 })
    vi.advanceTimersByTime(100)
    expect(d.busy).toBe(false)
  })

  it('leaves a card that leaves from its slot out of a phone switch\'s row', () => {
    const { host } = row(['a', 'b', 'c', 'd', 'e'], true)
    const d = new RowMotion()
    d.still(host, 'c', 335, 300)
    vi.advanceTimersByTime(400)
    d.withdraw(host, 'e', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(30)
    d.go(host, { id: 'd', W: 335, H: 300 })
    for (let i = 0; i < 10; i++) { vi.advanceTimersByTime(16); expect(d.drawsFace('e')).toBe(false) }
  })

  it('never moves the tray back off centre once a close has brought it there', () => {
    const { host } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    host.tray.dataset.pin = '100'
    d.go(host, null)
    vi.advanceTimersByTime(100)
    d.withdraw(host, 'b', { ms: 220, last: false, done: () => {} })
    let last = Number(host.tray.dataset.pin)
    for (let i = 0; i < 30; i++) {
      vi.advanceTimersByTime(16)
      const off = Number(host.tray.dataset.pin || 0)
      expect(off).toBeLessThanOrEqual(last + 1e-6)
      last = off
    }
  })

  it('lets the last card open on a phone leave from where it stands, not from its small slot', () => {
    const { host, parts } = row(['a'], true)
    const d = new RowMotion()
    d.still(host, 'a', 335, 300)
    vi.advanceTimersByTime(400)
    const a = parts.get('a') as CardParts
    const done = vi.fn()
    d.withdraw(host, 'a', { ms: 220, last: true, done })
    d.go(host, null)
    vi.advanceTimersByTime(150)
    expect(a.card.style.position).toBe('absolute')
    vi.advanceTimersByTime(200)
    expect(done).toHaveBeenCalledTimes(1)
  })

  it('takes a phone\'s hidden cards out of reach (tab order, taps) and gives the drawn ones back', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd', 'e'], true)
    // A row wide enough to show every small card whole when it comes back.
    const rect = (left: number, width: number) => () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = rect(0, 2000)
    ;['a', 'b', 'c', 'd', 'e'].forEach((id, i) => { (parts.get(id) as CardParts).slot.getBoundingClientRect = rect(20 + i * 174, 164) })
    const d = new RowMotion()
    d.still(host, 'c', 335, 300)
    vi.advanceTimersByTime(400)
    expect((parts.get('a') as CardParts).card.inert).toBe(true)
    expect((parts.get('e') as CardParts).card.inert).toBe(true)
    expect((parts.get('b') as CardParts).card.inert).toBe(false)
    expect((parts.get('d') as CardParts).card.inert).toBe(false)
    d.go(host, null)
    vi.advanceTimersByTime(600)
    expect(['a', 'b', 'd', 'e'].filter(id => (parts.get(id) as CardParts).card.inert)).toEqual([])
  })

  it('keeps a phone row\'s cut cards hidden but in reach after a close with reduced motion', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd', 'e'], true)
    const rect = (left: number, width: number) => () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = rect(0, 390)
    ;['a', 'b', 'c', 'd', 'e'].forEach((id, i) => { (parts.get(id) as CardParts).slot.getBoundingClientRect = rect(20 + i * 174, 164) })
    const reduced = { ...host, reduced: true }
    const d = new RowMotion()
    d.still(reduced, 'b', 335, 300)
    vi.advanceTimersByTime(50)
    d.go(reduced, null)
    vi.advanceTimersByTime(50)
    const e = (parts.get('e') as CardParts).card
    expect(e.dataset.cut).toBe('1')
    expect(e.style.opacity).toBe('0')
    expect(e.inert).toBe(false)
    // not drawn, so it takes no taps
    expect(e.style.pointerEvents).toBe('none')
  })

  it('hides a card that arrives while a phone card stands open, out of reach', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const extra = row(['z'], true).parts.get('z') as CardParts
    const host2 = { ...host, order: [...host.order, { id: 'z', parts: extra }], fresh: (id: string) => (id === 'z' ? extra : parts.get(id) ?? null) }
    d.still(host2, 'b', 335, 300)
    expect(extra.card.inert).toBe(true)
    expect(extra.card.style.opacity).toBe('0')
  })

  it('shows the card a leave slides into a phone row once it comes clear, before the leave ends', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    const rect = (left: number, width: number) => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = () => rect(0, 340)
    // Each slot stands where the widths before it put it, as the page lays the row out.
    const ids = ['a', 'b', 'c']
    ids.forEach((id, i) => {
      const s = (parts.get(id) as CardParts).slot
      s.getBoundingClientRect = () => {
        let x = 4
        for (const j of ids.slice(0, i)) { const o = (parts.get(j) as CardParts).slot; x += parseFloat(o.style.width) + 10 + (parseFloat(o.style.marginRight) || 0) }
        return rect(x, parseFloat(s.style.width))
      }
    })
    const d = new RowMotion()
    d.phoneCut(host)
    const c = (parts.get('c') as CardParts).card
    expect(c.dataset.cut).toBe('1')
    const done = vi.fn()
    d.withdraw(host, 'b', { ms: 220, last: false, done })
    vi.advanceTimersByTime(150)
    expect(done).not.toHaveBeenCalled()
    expect(c.dataset.cut).toBeUndefined()
    expect(c.style.opacity).toBe('')
  })

  it('lets a phone card the row had cut take taps once it opens', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd', 'e'], true)
    const rect = (left: number, width: number) => () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = rect(0, 390)
    ;['a', 'b', 'c', 'd', 'e'].forEach((id, i) => { (parts.get(id) as CardParts).slot.getBoundingClientRect = rect(20 + i * 174, 164) })
    const d = new RowMotion()
    d.phoneCut(host)
    const e = (parts.get('e') as CardParts).card
    expect(e.style.pointerEvents).toBe('none')
    d.go(host, { id: 'e', W: 335, H: 300 })
    vi.advanceTimersByTime(400)
    expect(e.dataset.cut).toBeUndefined()
    expect(e.style.pointerEvents).toBe('')
  })

  it('draws a phone card by how much of it is in view, in step with the row and on no clock', () => {
    const animate = HTMLElement.prototype.animate = vi.fn()
    const { host, parts } = row(['a', 'b', 'c'], true)
    let left = 400
    const rect = (l: number, width: number) => ({ left: l, right: l + width, width, top: 0, bottom: 100, height: 100, x: l, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = () => rect(0, 390)
    const c = parts.get('c') as CardParts
    c.slot.getBoundingClientRect = () => rect(left, 164)
    const d = new RowMotion()
    d.phoneCut(host)
    expect(c.card.dataset.cut).toBe('1')
    const seen: number[] = []
    for (left = 380; left >= 200; left -= 10) { d.phoneCut(host); seen.push(parseFloat(c.card.style.opacity || '1')) }
    expect(seen[0]).toBe(0)
    expect(seen.at(-1)).toBe(1)
    expect(seen.some(o => o > 0 && o < 1)).toBe(true)
    seen.forEach((o, i) => { if (i) expect(o).toBeGreaterThanOrEqual(seen[i - 1]) })
    expect(c.card.dataset.cut).toBeUndefined()
    expect(c.card.style.pointerEvents).toBe('')
    left = 400
    d.phoneCut(host)
    expect(c.card.style.opacity).toBe('0')
    expect(animate).not.toHaveBeenCalled()
  })

  it('withdraws a phone card part way into view from how much of it is drawn, never brighter', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    const rect = (l: number, width: number) => ({ left: l, right: l + width, width, top: 0, bottom: 100, height: 100, x: l, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = () => rect(0, 390)
    const c = parts.get('c') as CardParts
    c.slot.getBoundingClientRect = () => rect(280, 164)
    const d = new RowMotion()
    d.phoneCut(host)
    const drawn = parseFloat(c.card.style.opacity)
    expect(drawn).toBeGreaterThan(0)
    expect(drawn).toBeLessThan(1)
    d.withdraw(host, 'c', { ms: 220, last: false, done: vi.fn() })
    vi.advanceTimersByTime(20)
    expect(parseFloat(c.card.style.opacity)).toBeLessThanOrEqual(drawn)
  })

  it('keeps a phone card the row has cut hidden while it is withdrawn', () => {
    const { host, parts } = row(['a', 'b', 'c'], true)
    const rect = (l: number, width: number) => ({ left: l, right: l + width, width, top: 0, bottom: 100, height: 100, x: l, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = () => rect(0, 390)
    const c = parts.get('c') as CardParts
    c.slot.getBoundingClientRect = () => rect(400, 164)
    const d = new RowMotion()
    d.phoneCut(host)
    expect(c.card.dataset.cut).toBe('1')
    d.withdraw(host, 'c', { ms: 220, last: false, done: vi.fn() })
    for (const t of [20, 60, 60, 60]) { vi.advanceTimersByTime(t); expect(parseFloat(c.card.style.opacity || '1')).toBe(0) }
  })

  it('withdraws a phone peek still fading in from where that fade got to, never brighter', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd', 'e'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    d.withdraw(host, 'c', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(240)
    // d now fades in beside the open card; it is withdrawn early in that fade
    vi.advanceTimersByTime(30)
    const dc = (parts.get('d') as CardParts).card
    d.withdraw(host, 'd', { ms: 220, last: false, done: () => {} })
    const seen: number[] = []
    for (let i = 0; i < 14; i++) { vi.advanceTimersByTime(16); seen.push(parseFloat(dc.style.opacity || '1')) }
    seen.forEach((v, i) => { if (i) expect(v).toBeLessThanOrEqual(seen[i - 1] + 1e-6) })
    expect(seen[0]).toBeLessThan(1)
  })

  it('ends the resting row\'s fade on a phone card withdrawn while the row fades back in after a close', () => {
    const cancels = new Map<Element, ReturnType<typeof vi.fn>>()
    HTMLElement.prototype.animate = vi.fn(function (this: HTMLElement) {
      const cancel = vi.fn(); cancels.set(this, cancel)
      return { cancel, effect: { target: this } } as unknown as Animation
    })
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const rect = (left: number, width: number) => () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = rect(0, 390)
    ;['a', 'b', 'c', 'd'].forEach((id, i) => { (parts.get(id) as CardParts).slot.getBoundingClientRect = rect(20 + i * 90, 80) })
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    d.go(host, null)
    vi.advanceTimersByTime(50)
    const dc = (parts.get('d') as CardParts).card
    const fade = cancels.get(dc)
    expect(fade).toBeDefined()
    fade?.mockClear()
    d.withdraw(host, 'd', { ms: 220, last: false, done: () => {} })
    vi.advanceTimersByTime(20)
    expect(fade).toHaveBeenCalled()
  })

  it('stops a leave without telling the tray when it is let go (the list holds the card again)', () => {
    const { host } = row(['a', 'b'])
    const d = new RowMotion()
    const done = vi.fn()
    const m = d.withdraw(host, 'b', { ms: 220, last: false, done })
    vi.advanceTimersByTime(80)
    m.stop()
    vi.advanceTimersByTime(400)
    expect(done).not.toHaveBeenCalled()
    expect(d.leaving('b')).toBe(false)
  })
})

describe('an answered phone card holding its done face', () => {
  // The tray lets go of the answered card (`drop`) and closes the row; the card stays where it
  // stood open until its flight takes it. Its own small slot may be one the resting row cuts.
  const answered = (via: 'still' | 'switch') => {
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const rect = (left: number, width: number) => () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    host.strip.getBoundingClientRect = rect(0, 390)
    ;['a', 'b', 'c', 'd'].forEach((id, i) => { (parts.get(id) as CardParts).slot.getBoundingClientRect = rect(20 + i * 174, 164) })
    const d = new RowMotion()
    if (via === 'still') d.still(host, 'c', 335, 300)
    else {
      d.go(host, { id: 'a', W: 335, H: 300 })
      vi.advanceTimersByTime(600)
      d.go(host, { id: 'c', W: 335, H: 300 })
    }
    vi.advanceTimersByTime(600)
    const c = (parts.get('c') as CardParts).card
    expect(c.style.position).toBe('absolute')
    d.drop('c')
    d.go(host, null)
    return { c }
  }

  for (const via of ['still', 'switch'] as const) {
    it(`stays drawn on every frame of the close whose small slot the row cuts (${via})`, () => {
      const { c } = answered(via)
      for (let i = 0; i < 40; i++) {
        expect(c.style.opacity).not.toBe('0')
        expect(c.dataset.cut).toBeUndefined()
        expect(c.style.position).toBe('absolute')
        vi.advanceTimersByTime(16)
      }
    })
  }
})
