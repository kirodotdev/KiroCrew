import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computerPace } from './pace'
import { TraySlide, drawPin } from './traySlide'

/** Where the tray rests. */
const REST = 100

/** A tray laid out at REST, seen where its pin draws it. */
function tray(): HTMLElement {
  const el = document.createElement('div')
  el.getBoundingClientRect = () => new DOMRect(REST + Number(el.dataset.pin || 0), 0, 600, 100)
  document.body.appendChild(el)
  return el
}
const left = (el: HTMLElement) => el.getBoundingClientRect().left

beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }) })
afterEach(() => { vi.useRealTimers(); document.body.replaceChildren() })

describe('the tray going to its place', () => {
  it('starts with its left edge where it was, goes one way, and says once that it is there', () => {
    const el = tray(), slide = new TraySlide(), there = vi.fn()
    slide.atRest = there
    slide.keep(el, 180)
    expect(left(el)).toBe(180)
    expect(el.style.transform).toBe('translateX(80.00px)')
    const seen = [left(el)]
    const until = performance.now() + computerPace(true).ms + 100
    while (performance.now() < until) { vi.advanceTimersToNextFrame(); seen.push(left(el)) }
    for (let i = 1; i < seen.length; i++) expect(seen[i]).toBeLessThanOrEqual(seen[i - 1])
    expect(seen.some(x => x > REST + 1 && x < 179)).toBe(true)
    expect(left(el)).toBe(REST)
    expect(el.style.transform).toBe('')
    expect(there).toHaveBeenCalledTimes(1)
  })

  it('stays where it is drawn once it is stopped', () => {
    const el = tray(), slide = new TraySlide(), there = vi.fn()
    slide.atRest = there
    slide.keep(el, 20)
    for (let i = 0; i < 5; i++) vi.advanceTimersToNextFrame()
    const at = left(el)
    expect(at).toBeGreaterThan(20)
    expect(at).toBeLessThan(REST)
    slide.stop()
    vi.advanceTimersByTime(1000)
    expect(left(el)).toBe(at)
    expect(there).not.toHaveBeenCalled()
  })

  it('is asked again on its way: it goes on from where it is drawn', () => {
    const el = tray(), slide = new TraySlide()
    slide.keep(el, 180)
    for (let i = 0; i < 5; i++) vi.advanceTimersToNextFrame()
    const at = left(el)
    slide.keep(el, at)
    expect(left(el)).toBeCloseTo(at, 5)
    vi.advanceTimersByTime(computerPace(true).ms + 100)
    expect(left(el)).toBe(REST)
  })

  it('does not move for less than half a pixel', () => {
    const el = tray(), frame = vi.spyOn(window, 'requestAnimationFrame')
    new TraySlide().keep(el, REST + 0.3)
    expect(left(el)).toBe(REST)
    expect(frame).not.toHaveBeenCalled()
    frame.mockRestore()
  })

  it('draws no transform at its place', () => {
    const el = tray()
    drawPin(el, -12.345)
    expect(el.style.transform).toBe('translateX(-12.35px)')
    drawPin(el, 0)
    expect(el.style.transform).toBe('')
    expect(el.dataset.pin).toBe('0')
  })
})
