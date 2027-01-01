import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { springAt } from '../../utils/keyboardSpring'
import { drawsFrame, keyboardPace, phonePace } from './pace'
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

  it('sets off when its field is left, before the page is told, and goes one way', () => {
    const { s, lift } = typing(kind)
    s.place(area, null)
    field.blur()
    expect(s.left(lift)).toBe(true)
    if (kind === 'iPhone') bottom = TALL
    s.place(area, keyboardPace(false, KB, 0, 32))
    expect(frames(1)[0]).toBeCloseTo(TALL - KB, 5)
    const way = frames(40)
    way.forEach((y, i) => { if (i) expect(y).toBeGreaterThanOrEqual(way[i - 1]) })
    expect(way.at(-1)).toBe(TALL)
    expect(s.left(lift)).toBe(false)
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

/** How high the keyboard is *t* ms after it set off, which has *below* px to go under the page. */
const keyboard = (up: boolean, below: number, t: number) => springAt({ from: up ? -below : KB, to: up ? KB : -below, velocity: 0, rate: 23.5 }, t)

/** The next frame, as a clock that draws in it tells of it. */
const nextFrame = () => { vi.advanceTimersByTime(FRAME); drawsFrame(performance.now()) }

it.each([[true, 0], [false, 0]])('goes on the keyboard\'s own spring (up=%s), which has %i px more to go under the page', (up, below) => {
  const { ms, curve } = keyboardPace(up, KB, below)
  for (let t = 0; t < ms; t += FRAME) {
    expect(up ? KB * curve(t / ms) : KB * (1 - curve(t / ms))).toBeCloseTo(Math.max(0, keyboard(up, below, t)), 5)
    nextFrame()
  }
  expect(curve(1)).toBe(1)
})

it('sets off with a keyboard that comes from under the page, and is a little behind it on the way', () => {
  const { ms, curve } = keyboardPace(true, KB, 64)
  let behind = 0
  for (let t = 0; t < ms; t += FRAME / 4) {
    const over = KB * curve(t / ms), own = Math.max(0, keyboard(true, 64, t))
    if (t <= 60) expect(over).toBeCloseTo(own, 5)
    expect(over).toBeLessThanOrEqual(own + 1e-6)
    expect(over).toBeGreaterThanOrEqual(Math.max(0, keyboard(true, 64, t - 10)) - 1e-6)
    behind = Math.max(behind, own - over)
  }
  expect(behind).toBeGreaterThan(5)
  expect(curve(1)).toBe(1)
})

/** Its steps down, one a frame, from *late* ms after the keyboard set off. */
const down = (late: number) => {
  const { ms, curve } = keyboardPace(false, KB, 64), steps = []
  let was = KB * (1 - curve(0))
  for (let t = late; t <= ms; t += FRAME) {
    nextFrame()
    const over = KB * (1 - curve(t / ms))
    expect(over).toBeGreaterThanOrEqual(Math.max(0, keyboard(false, 64, t)) - 0.1)
    steps.push(was - over)
    was = over
  }
  expect(was).toBeLessThan(0.1)
  return steps
}
/** The most the keyboard goes in one frame. */
const FASTEST = (KB + 64) * (23.5 / Math.E / 1000) * FRAME

it('comes softly to rest with the keyboard on its way under the page', () => {
  const steps = down(0), moves = steps.filter(d => d > 0.25)
  expect(Math.max(...steps)).toBeLessThan(FASTEST + 1)
  expect(Math.min(...steps)).toBeGreaterThanOrEqual(-1e-6)
  expect(moves.at(-1)).toBeLessThan(5)
})

/** Each step shorter than the one before, and there within *most* frames: more of them where it catches up and goes on with the keyboard. That goes by the clock, so a step after a late or a short frame can be *spare* px longer. */
const chases = (steps: number[], most = 7, spare = 0) => {
  const moves = steps.filter(d => Math.abs(d) > 0.25)
  expect(moves.length).toBeLessThanOrEqual(most)
  moves.slice(1).forEach((d, k) => expect(d).toBeLessThan(moves[k] + spare))
  expect(moves.at(-1)).toBeLessThan(10)
}

it.each([75, 120])('goes after a keyboard that has been going for %i ms in ever shorter steps', late => chases(down(late)))

it.each([[60, 0], [60, 10], [1000, 0]])('stays until the page has its height back after %i ms, then takes ever shorter steps, that frame %i ms late', (back, late) => {
  let t = 0
  const { ms, curve } = keyboardPace(false, KB, 64, 0, 0, 100, () => t >= back), over: number[] = []
  for (let i = 0; i * FRAME <= ms; i++) {
    t = i * FRAME + (i === 4 ? late : 0)
    // The card and what it stands on ask for one frame each, a moment apart: it is one step for both.
    over.push(KB * (1 - curve(t / ms)))
    expect(KB * (1 - curve((t + 5) / ms))).toBeCloseTo(over[i], 5)
    nextFrame()
  }
  const starts = over.findIndex(y => y < KB - 0.01)
  expect(starts).toBe(back < 100 ? 4 : 6)
  over.slice(starts).forEach((y, i) => expect(y).toBeGreaterThanOrEqual(keyboard(false, 64, (starts + i) * FRAME + (i ? 0 : late)) - 0.1))
  chases(over.slice(1).map((y, i) => over[i] - y), 13, 2 * late)
  expect(over.at(-1)).toBeLessThan(0.1)
})

it('takes no longer step than the one before on a phone that draws half as many frames, with a render between two of them', () => {
  const { ms, curve } = keyboardPace(false, KB, 64), over = [KB]
  for (let t = 60; t <= ms; t += 2 * FRAME) {
    over.push(KB * (1 - curve(t / ms)))
    expect(KB * (1 - curve((t + 20) / ms))).toBeCloseTo(over.at(-1)!, 5)
    nextFrame()
  }
  chases(over.slice(1).map((y, i) => over[i] - y))
})

it.each([0, 100])('is in one place for all that is drawn in a frame, whichever is drawn first, held for %i ms', still => {
  const T0 = performance.now(), row: number[] = [], tray: number[] = []
  let ask = (_: number) => 0
  const draws = (into: number[]) => { const run = (at: number) => { drawsFrame(at); into.push(ask(performance.now() - T0)); requestAnimationFrame(run) }; requestAnimationFrame(run) }
  // The row's own clock runs already as the keyboard goes.
  draws(row)
  const { ms, curve } = keyboardPace(false, KB, 64, 0, 0, still, () => performance.now() - T0 >= 70)
  ask = t => KB * (1 - curve(t / ms))
  expect(ask(5)).toBe(KB)
  draws(tray)
  vi.advanceTimersByTime(300)
  expect(row.length).toBeGreaterThan(15)
  expect(row).toEqual(tray)
  if (!still) expect(row[0]).toBeLessThan(KB - 1)
})

it('is there as soon when the only frame before it sets off came close behind a late one', () => {
  let t = 0
  const { ms, curve } = keyboardPace(false, KB, 64, 0, 0, 100, () => t >= 80), over: number[] = []
  for (t of [0, 74, 80, 97, 113, 130, 147, 163, 180, 197, 213, 230, 247, 263, 280]) {
    over.push(KB * (1 - curve(t / ms)))
    expect(over.at(-1)).toBeGreaterThanOrEqual(keyboard(false, 64, t) - 0.1)
    nextFrame()
  }
  chases(over.slice(1).map((y, i) => over[i] - y), 11)
  expect(over.at(-1)).toBeLessThan(0.1)
})

it('is there as soon when two of the first three frames are short', () => {
  let t = 0
  const { ms, curve } = keyboardPace(false, KB, 64, 0, 0, 100, () => t >= 80), over: number[] = []
  for (t of [0, 74, 80, 110, 113, 130, 147, 163, 180, 197]) {
    over.push(KB * (1 - curve(t / ms)))
    nextFrame()
  }
  chases(over.slice(1).map((y, i) => over[i] - y), 9, 4)
  expect(over.at(-1)).toBeLessThan(0.1)
})

it('turns round at the speed it has', () => {
  const goes = keyboardPace(false, KB, 64)
  for (let t = 0; t <= 80; t += FRAME) {
    goes.curve(t / goes.ms)
    nextFrame()
  }
  const speed = goes.rises?.() ?? 0
  expect(speed).toBeLessThan(-1000)
  const comes = keyboardPace(true, 150, 0, 0, speed)
  expect((150 * (comes.curve(1 / comes.ms) - comes.curve(0)) * 1000)).toBeCloseTo(speed, -3)
  expect(comes.curve(1)).toBe(1)
})

it.each([[-20, 45], [-20, -45], [30, 40], [30, -40]])('goes over to a keyboard found out %i ms after it set off to be %i ms ahead of what it was taken for', (from, sooner) => {
  const goes = keyboardPace(true, KB, 64), over = (t: number) => KB * goes.curve(Math.max(0, t) / goes.ms)
  const was = over(from)
  goes.retime!(from, sooner)
  expect(over(from)).toBeCloseTo(was, 5)
  let seen = was
  for (let t = from + FRAME; t < 420; t += FRAME) {
    const step = over(t) - seen
    expect(step).toBeGreaterThanOrEqual(-1e-6)
    expect(step).toBeLessThan(KB * 0.27)
    seen = over(t)
    // On it by then, or a little behind.
    if (t > from + 150 && t < goes.ms) {
      expect(seen).toBeLessThan(Math.max(0, keyboard(true, 64, t + sooner)) + 12)
      expect(seen).toBeGreaterThan(Math.max(0, keyboard(true, 64, t + sooner - 10)) - 12)
    }
  }
  expect(seen).toBeCloseTo(KB, 5)
})
