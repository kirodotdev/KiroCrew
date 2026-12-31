import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { phonePace } from './pace'
import { TrayStand } from './trayStand'

// A phone 844 px tall whose keyboard is 336. iOS leaves the window as it is and covers its bottom (*lift*);
// Android makes the window itself shorter. The tray's area stands on what is left.
const TALL = 844, KB = 336, FRAME = 1000 / 60
const pace = phonePace(true)
let field: HTMLTextAreaElement, area: HTMLElement, bottom: number, win: number

/** The area as the page has laid it out, with what is drawn over that. */
const drawn = () => bottom + parseFloat(/^0px (.+)px$/.exec(area.style.translate)?.[1] ?? '0')

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['performance', 'requestAnimationFrame', 'cancelAnimationFrame', 'setTimeout', 'clearTimeout'] })
  win = TALL
  vi.stubGlobal('innerWidth', 390)
  Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => win })
  field = document.body.appendChild(document.createElement('textarea'))
  area = document.body.appendChild(document.createElement('div'))
  bottom = TALL
  area.getBoundingClientRect = () => new DOMRect(0, drawn() - 100, 390, 100)
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); field.remove(); area.remove() })

/** What each browser tells of a keyboard *up*: what it covers, and how tall the window is. */
const KINDS = {
  iPhone: (up: boolean) => { bottom = TALL - (up ? KB : 0); return up ? KB : 0 },
  Android: (up: boolean) => { win = TALL - (up ? KB : 0); bottom = win; return 0 },
}
const typing = (kind: keyof typeof KINDS) => {
  const s = new TrayStand()
  s.noteHeight()
  field.focus()
  const lift = KINDS[kind](true)
  s.noteHeight()
  return { s, lift }
}
const frames = (n: number) => Array.from({ length: n }, () => { vi.advanceTimersByTime(FRAME); return drawn() })

describe.each(['iPhone', 'Android'] as const)('the tray\'s stand over the keyboard of an %s', kind => {
  it('goes from the keyboard to the page\'s end in one way when a press puts the keyboard away, whenever the page is told', () => {
    const { s, lift } = typing(kind)
    s.place(area, null)
    expect(drawn()).toBe(TALL - KB)
    expect(s.leave(lift)).toBe(true)
    expect(document.activeElement).not.toBe(field)
    // The page's own layout takes it as gone at once; on Android the window is still short.
    if (kind === 'iPhone') bottom = TALL
    s.place(area, pace)
    expect(drawn()).toBeCloseTo(TALL - KB, 5)
    expect([s.rests, s.height]).toEqual([TALL, TALL])
    const way = frames(12)
    KINDS[kind](false)
    s.place(area, pace)
    expect(s.gone(0)).toBe(true)
    s.going = false
    way.push(...frames(20))
    // On the curve from first to last, within the frame it was drawn in: no step back, no stop, no start again.
    const on = (i: number) => TALL - KB + KB * pace.curve(Math.min(1, (i * FRAME) / pace.ms))
    way.forEach((y, i) => { expect(y).toBeGreaterThanOrEqual(on(i) - 0.1); expect(y).toBeLessThanOrEqual(on(i + 1) + 0.1) })
    expect(area.style.translate).toBe('')
  })

  it('stands at its end at once when it comes up as the keyboard goes', () => {
    const { s, lift } = typing(kind)
    s.leave(lift)
    if (kind === 'iPhone') bottom = TALL
    s.place(area, pace)
    expect([drawn(), s.rests, s.off]).toEqual([TALL, TALL, 0])
  })

  it('tells a render one place for as long as nothing new is drawn, and that is where it is drawn', () => {
    const { s } = typing(kind)
    s.place(area, null)
    KINDS[kind](false)
    s.place(area, pace)
    frames(3)
    const off = s.off
    expect(off).toBeLessThan(-1)
    expect(drawn() - s.off).toBeCloseTo(s.rests, 1)
    // The clock goes on, and no frame has come.
    const read = vi.spyOn(performance, 'now').mockReturnValue(performance.now() + 5)
    expect(s.off).toBe(off)
    expect(s.offNow).toBeGreaterThan(off)
    read.mockRestore()
  })

  it('knows of the keyboard after the press has moved the focus off the field', () => {
    const { s, lift } = typing(kind)
    expect(s.press(lift)).toBe(true)
    field.blur()
    expect(s.leave(lift)).toBe(true)
  })
})

it('puts nothing away with no keyboard up, a field focused or not, nor on a click long after the press', () => {
  const s = new TrayStand()
  s.noteHeight()
  expect(s.leave(0)).toBe(false)
  field.focus()
  expect(s.leave(0)).toBe(false)
  expect(document.activeElement).toBe(field)
  s.press(KB)
  field.blur()
  vi.advanceTimersByTime(1500)
  expect(s.leave(KB)).toBe(false)
})

describe('the window an open card takes its height from', () => {
  it('stays as it was at the opening while the browser\'s bars come and go, and starts anew on a turned phone', () => {
    const s = new TrayStand()
    win = 664
    s.opens()
    win = 744
    expect([s.openHeight, s.height]).toEqual([664, 744])
    // The next card opens in the same row: still the first one's window.
    s.opens()
    expect(s.openHeight).toBe(664)
    vi.stubGlobal('innerWidth', 844)
    win = 390
    expect(s.openHeight).toBe(390)
    win = 340
    expect(s.openHeight).toBe(390)
  })

  it('gives way to a keyboard that makes the window shorter, and comes back after it', () => {
    const s = new TrayStand()
    s.opens()
    win = TALL - KB
    expect(s.openHeight).toBe(TALL - KB)
    win = TALL
    expect(s.openHeight).toBe(TALL)
  })

  it('is the window as it stands for a card opened after the last one closed', () => {
    const s = new TrayStand()
    win = 664
    s.opens()
    s.closes()
    win = 744
    s.opens()
    expect(s.openHeight).toBe(744)
  })
})
