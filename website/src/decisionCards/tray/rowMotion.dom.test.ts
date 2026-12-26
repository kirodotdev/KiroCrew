import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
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
afterEach(() => { vi.useRealTimers(); document.body.replaceChildren(); HTMLElement.prototype.animate = jsdomAnimate })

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

  it('takes a side card faded out by a close out of reach before it goes back to its slot', () => {
    const { host, parts } = row(['a', 'b', 'c', 'd'], true)
    const d = new RowMotion()
    d.still(host, 'b', 335, 300)
    vi.advanceTimersByTime(400)
    const c = (parts.get('c') as CardParts).card
    expect(c.inert).toBe(false)
    d.go(host, null)
    // past the close's 68 ms side-card fade, inside its 210 ms close
    vi.advanceTimersByTime(100)
    expect(c.inert).toBe(true)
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
    // past the close's 68 ms peek fade, inside the 220 ms leave: still drawn, fading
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

  it('waits for a switch to land the card it closes before that card leaves', () => {
    const { host, parts } = row(['a', 'b', 'c'])
    const d = new RowMotion()
    d.go(host, { id: 'a', W: 420, H: 300 })
    vi.advanceTimersByTime(400)
    d.go(host, { id: 'b', W: 420, H: 300 })
    vi.advanceTimersByTime(100)
    const done = vi.fn()
    d.withdraw(host, 'a', { ms: 220, last: false, done })
    vi.advanceTimersByTime(100)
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
