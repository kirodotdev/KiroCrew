import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { panOpen, sideways, stickLeft, wheelOpen } from './rowPan'

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.runOnlyPendingTimers(); vi.useRealTimers(); document.body.replaceChildren() })

/** A row of 1300 px in a view of 730, scrolled to 100, with an open card in it. */
function row() {
  const strip = document.createElement('div'), slot = document.createElement('div'), card = document.createElement('button')
  slot.appendChild(card); strip.appendChild(slot); document.body.appendChild(strip)
  let x = 100
  Object.defineProperty(strip, 'scrollLeft', { get: () => x, set: (v: number) => { x = Math.max(0, Math.min(570, v)) } })
  Object.defineProperty(strip, 'scrollWidth', { value: 1300 })
  Object.defineProperty(strip, 'clientWidth', { value: 730 })
  return { strip, slot, card }
}
const wheel = (o: { deltaX?: number; deltaY?: number; deltaMode?: number; shiftKey?: boolean }) => {
  const e = new WheelEvent('wheel', { cancelable: true, bubbles: true, ...o })
  // jsdom's wheel event leaves the keys out.
  Object.defineProperty(e, 'shiftKey', { value: !!o.shiftKey })
  return e
}

describe('a wheel over the row with a card open', () => {
  it.each([
    ['a trackpad sideways', { deltaX: 40, deltaY: 6 }, 40],
    ['Shift and an upright wheel', { deltaY: 100, shiftKey: true }, 100],
    ['Shift and a wheel the browser has turned already', { deltaX: 100, shiftKey: true }, 100],
    ['a wheel that counts in lines', { deltaY: 3, shiftKey: true, deltaMode: 1 }, 48],
    ['an upright wheel', { deltaY: 100 }, 0],
    ['a trackpad up or down', { deltaX: 6, deltaY: 40 }, 0],
  ])('%s', (_n, how, far) => {
    const { strip, slot, card } = row(), e = wheel(how)
    expect(sideways(e)).toBe(far)
    card.addEventListener('wheel', w => wheelOpen(w, strip, slot, false))
    card.dispatchEvent(e)
    expect(strip.scrollLeft).toBe(100 + far)
    // One that goes up or down stays the open card's own.
    expect(e.defaultPrevented).toBe(far !== 0)
    expect(slot.dataset.scroll).toBe(far ? String(100 + far) : undefined)
  })

  it('leaves the row to a motion that runs, and keeps the browser from going a page back', () => {
    const { strip, slot, card } = row(), e = wheel({ deltaX: 40 })
    card.addEventListener('wheel', w => wheelOpen(w, strip, slot, true))
    card.dispatchEvent(e)
    expect([strip.scrollLeft, e.defaultPrevented]).toEqual([100, true])
  })
})

describe('a finger on the row with a card open', () => {
  const touch = (type: string, x: number, y: number) => Object.assign(new MouseEvent(type, { clientX: x, clientY: y, bubbles: true, cancelable: true }), { pointerId: 1, isPrimary: true, pointerType: 'touch' })
  const drag = (to: [number, number][]) => {
    const { strip, slot, card } = row(), clicked = vi.fn()
    card.addEventListener('click', clicked)
    card.addEventListener('pointerdown', e => panOpen(e, strip, slot, true, () => true))
    card.dispatchEvent(touch('pointerdown', 300, 300))
    for (const [x, y] of to) card.dispatchEvent(touch('pointermove', x, y))
    card.dispatchEvent(touch('pointerup', ...to[to.length - 1]))
    card.click()
    return { strip, card, clicked }
  }

  it('takes the row with it, and is no press on what it came down on; the next press is one', () => {
    const { strip, card, clicked } = drag([[280, 301], [240, 302]])
    expect(strip.scrollLeft).toBe(160)
    expect(clicked).not.toHaveBeenCalled()
    vi.advanceTimersByTime(60)
    card.click()
    expect(clicked).toHaveBeenCalledTimes(1)
  })

  it.each<[string, [number, number][]]>([['goes up or down', [[302, 260], [200, 200]]], ['stays where it is', [[302, 301]]]])('leaves the row where it is when it %s', (_n, to) => {
    const { strip, clicked } = drag(to)
    expect(strip.scrollLeft).toBe(100)
    expect(clicked).toHaveBeenCalled()
  })
})

describe('where an open card stands', () => {
  const box = { left: 100, right: 830 }
  it.each([
    ['on its place', 300, 420, 0, 300],
    ['at the left end', -200, 420, 0, 108],
    ['at the right end', 900, 420, 0, 402],
    ['at the left end, wider than the row', -50, 800, 0, 108],
    ['past a short row\u2019s end, as it rests', 150, 700, 28, 150],
  ])('%s', (_n, slot, w, past, l) => { expect(stickLeft(box, slot, w, past)).toBe(l) })
})
