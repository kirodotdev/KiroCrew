import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RowMotion, type RowHost } from './rowMotion'
import type { CardParts } from './trayMotion'

// A row as `DecisionTray` and `TrayCard` draw it, every part a motion moves included: the area, the
// tray with its plate, the row's box and its strip of slots, the controls after it, and in each slot
// a card with its cover, its rider, and its content layer holding the small face, the open face and
// the one title (each face with its title's place).
function row(ids: string[], narrow: boolean): RowHost {
  const area = document.createElement('section'), tray = document.createElement('div'), plate = document.createElement('div')
  const box = document.createElement('div'), strip = document.createElement('div'), content = document.createElement('div'), ctrl = document.createElement('div')
  area.dataset.testid = 'decision-tray-area'
  plate.dataset.trayPlate = ''
  area.appendChild(tray); tray.append(plate, box, ctrl); box.appendChild(strip); strip.appendChild(content); document.body.appendChild(area)
  const parts = new Map<string, CardParts>()
  for (const id of ids) {
    const slot = document.createElement('div'), card = document.createElement('article')
    const cover = document.createElement('div'), rider = document.createElement('div'), layer = document.createElement('div')
    const small = document.createElement('button'), large = document.createElement('div'), title = document.createElement('div')
    const smallSlot = document.createElement('span'), heading = document.createElement('h3')
    smallSlot.dataset.titleSlot = ''; heading.dataset.titleSlot = ''
    smallSlot.textContent = heading.textContent = title.textContent = `Card ${id}`
    small.appendChild(smallSlot); large.appendChild(heading)
    layer.append(small, large, title); card.append(cover, rider, layer)
    slot.style.width = '164px'
    slot.dataset.w = '164'
    slot.appendChild(card); content.appendChild(slot)
    parts.set(id, { tray, strip, slot, card, small, large, rider, title, cover, layer })
  }
  return {
    tray, strip, content, gap: 10, narrow, reduced: false, w0: 164,
    order: ids.map(id => ({ id, parts: parts.get(id) as CardParts })),
    fresh: id => parts.get(id) ?? null,
  }
}

/** Where *key* is defined on *obj* or its prototypes, so it can be spied on there. */
const owner = (obj: object, key: string): object | null => {
  for (let o: object | null = obj; o; o = Object.getPrototypeOf(o)) if (Object.prototype.hasOwnProperty.call(o, key)) return o
  return null
}

// A layout read: every box, offset and scroll metric, and every computed style.
const READS: [object, string, 'get' | null][] = [
  [Element.prototype, 'getBoundingClientRect', null], [Element.prototype, 'getClientRects', null],
  [Object.getPrototypeOf(document.createRange()) as object, 'getBoundingClientRect', null], [Object.getPrototypeOf(document.createRange()) as object, 'getClientRects', null],
  ...['offsetWidth', 'offsetHeight', 'offsetLeft', 'offsetTop', 'offsetParent', 'clientWidth', 'clientHeight', 'scrollWidth', 'scrollHeight', 'scrollLeft', 'scrollTop']
    .map((k): [object, string, 'get'] => [HTMLElement.prototype, k, 'get']),
]
// A layout write: a box's size, place or margin.
const LAYOUT = /^(width|height|left|top|right|bottom|(min|max)-(width|height)|margin(-(left|right|top|bottom))?|padding(-(left|right|top|bottom))?)$/

describe('the row\u2019s open, close and switch', () => {
  /** A spy as far as this test reads it: how often it was called. */
  type Calls = { mock: { calls: readonly unknown[] } }
  let spies: Calls[] = []
  let writes: string[] = []
  let finish: Calls
  const nativeAnimate = HTMLElement.prototype.animate

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    // No Web Animations here: the phone row's fade needs only a handle it can cancel.
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
    spies = []
    for (const [obj, key, kind] of READS) {
      const at = owner(obj, key)
      if (!at) continue
      spies.push(kind ? vi.spyOn(at as Record<string, number>, key, kind) : vi.spyOn(at as Record<string, () => unknown>, key))
    }
    spies.push(vi.spyOn(globalThis, 'getComputedStyle'))
    // Every inline style write goes through `setProperty` (the camel-case setters call it too).
    writes = []
    const style = owner(document.body.style, 'setProperty') as { setProperty: (name: string, value: string | null, priority?: string) => void }
    const set = style.setProperty
    vi.spyOn(style, 'setProperty').mockImplementation(function (this: CSSStyleDeclaration, name: string, value: string | null, priority?: string) {
      if (LAYOUT.test(name)) writes.push(`${name}: ${value}`)
      return set.call(this, name, value, priority)
    })
    finish = vi.spyOn(RowMotion.prototype as unknown as { finish: (...a: unknown[]) => void }, 'finish')
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
    document.body.replaceChildren()
    HTMLElement.prototype.animate = nativeAnimate
  })

  const reads = () => spies.reduce((n, s) => n + s.mock.calls.length, 0)

  /**
   * Run *start* (the motion's start, and its first frame), then every frame until the clock stops.
   * Returns what each frame between the start and the end read and wrote; a frame that ends a
   * motion (`finish`, which lays the row out) is its end and is not counted.
   */
  const frames = (d: RowMotion, start: () => void): { frame: number; reads: number; writes: string[] }[] => {
    start()
    const seen: { frame: number; reads: number; writes: string[] }[] = []
    for (let i = 0; i < 120 && d.busy; i++) {
      const r0 = reads(), w0 = writes.length, f0 = finish.mock.calls.length
      vi.advanceTimersByTime(16)
      if (finish.mock.calls.length > f0) continue
      seen.push({ frame: i, reads: reads() - r0, writes: writes.slice(w0) })
    }
    expect(d.busy).toBe(false)
    return seen
  }

  const motions: [string, boolean][] = [['a wide page', false], ['a phone', true]]
  it.each(motions)('reads no layout and writes no size, place or margin on any frame between a motion\u2019s start and its end (%s)', (_page, narrow) => {
    const host = row(['a', 'b', 'c', 'd', 'e'], narrow)
    const d = new RowMotion()
    const W = narrow ? 335 : 420
    const runs = {
      open: frames(d, () => d.go(host, { id: 'b', W, H: 300 })),
      switch: frames(d, () => d.go(host, { id: 'c', W, H: 300 })),
      close: frames(d, () => d.go(host, null)),
    }
    for (const [name, seen] of Object.entries(runs)) {
      // Each motion ran its frames (the test watched something).
      expect(seen.length, name).toBeGreaterThan(5)
      expect(seen.filter(f => f.reads > 0), name).toEqual([])
      // But once on a wide page: a closing card's one title line takes its small width, for its dots (`cardFrame`).
      expect(seen.flatMap(f => f.writes), name).toEqual(narrow || name === 'open' ? [] : ['width: 164.00px'])
    }
  })
})
