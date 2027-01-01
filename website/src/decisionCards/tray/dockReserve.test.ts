import { describe, expect, it } from 'vitest'
import { DockReserve, LAST_WITHDRAW, type ReserveClock } from './dockReserve'
import { DOCK_IN_MS, TRAY_OUT_MS, WITHDRAW_MS } from './constants'
import { computerPace, phonePace } from './pace'

const FRAME = 1000 / 60
const H = 140

/** A clock that runs only when the test steps it, one 60 Hz frame at a time. */
function fakeClock() {
  let t = 0, id = 0
  const q = new Map<number, () => void>()
  const clock: ReserveClock = {
    now: () => t,
    raf: cb => { q.set(++id, cb); return id },
    cancel: i => { q.delete(i) },
  }
  const step = () => { t += FRAME; const cbs = [...q.values()]; q.clear(); for (const cb of cbs) cb() }
  return { clock, step, pending: () => q.size }
}

function setup(reduced = false) {
  const c = fakeClock()
  const section = document.createElement('section'), inner = document.createElement('div')
  const r = new DockReserve(c.clock, reduced)
  r.attach(section, inner)
  const room = () => (section.style.height === '' ? null : parseFloat(section.style.height))
  const drop = () => { const m = inner.style.transform.match(/translateY\(([-\d.]+)px\)/); return m ? +m[1] : 0 }
  /** Every frame until the room stops moving: the room and the content's top on each. */
  const run = (natural: number) => {
    const out: { room: number; top: number }[] = []
    for (let i = 0; i < 120 && c.pending(); i++) {
      c.step()
      const h = room() ?? natural
      // The content's top above the area's bottom edge: the room's top.
      out.push({ room: h, top: natural - drop() })
    }
    return out
  }
  return { r, section, inner, room, drop, run, step: c.step, pending: c.pending }
}

const steps = (xs: number[]) => xs.slice(1).map((v, i) => Math.abs(v - xs[i]))

describe('the height of the dock\'s area', () => {
  it('a page that loads with the dock shown keeps its room as it is', () => {
    const s = setup()
    s.r.measure(H, 'slide')
    expect(s.room()).toBeNull()
    expect(s.pending()).toBe(0)
  })

  it('grows over the arrival, never by more than a fifth of the dock in one frame, the dock rising with it', () => {
    const s = setup()
    s.r.measure(0, 'slide')
    s.r.measure(H, 'slide')
    // The first frame on screen still gives the room it gave: nothing above moves at once.
    expect(s.room()).toBe(0)
    expect(s.drop()).toBeCloseTo(H, 5)
    const f = s.run(H)
    const rooms = [0, ...f.map(x => x.room)]
    expect(f.length).toBeGreaterThanOrEqual(Math.floor(DOCK_IN_MS / FRAME) - 1)
    expect(Math.max(...steps(rooms))).toBeLessThan(H / 5)
    // Rising only, and its top always on the room's top (no gap, no overlap).
    for (let i = 1; i < rooms.length; i++) expect(rooms[i]).toBeGreaterThanOrEqual(rooms[i - 1] - 1e-6)
    for (const x of f) expect(x.top).toBeCloseTo(x.room, 1)
    // At its end the area takes its own height again.
    expect(s.room()).toBeNull()
    expect(s.inner.style.transform).toBe('')
    expect(s.inner.style.clipPath).toBe('')
  })

  it('closes over the exit from its first frame while the dock is still there, and lets go once it has gone', () => {
    const s = setup()
    s.r.measure(H, 'slide')
    s.r.leave(H)
    const f = s.run(H)
    const rooms = [H, ...f.map(x => x.room)]
    expect(f.length).toBeGreaterThanOrEqual(Math.floor(TRAY_OUT_MS / FRAME) - 1)
    expect(Math.max(...steps(rooms))).toBeLessThan(H / 5)
    for (let i = 1; i < rooms.length; i++) expect(rooms[i]).toBeLessThanOrEqual(rooms[i - 1] + 1e-6)
    // The dock sinks with the room: its top on the room's top in every frame, cut by the area's bottom edge.
    for (const x of f) expect(x.top).toBeCloseTo(x.room, 1)
    // The exit has not ended: the room stays closed although the dock is still in the content.
    expect(s.room()).toBe(0)
    // The dock's element goes: nothing moves, and the area takes its own (now empty) height.
    s.r.measure(0, 'slide')
    expect(s.pending()).toBe(0)
    expect(s.room()).toBeNull()
    expect(s.drop()).toBe(0)
  })

  it('a dock that leaves in one frame (its last card withdrawn, already faded) still closes its room over time', () => {
    const s = setup()
    s.r.measure(H, 'slide')
    s.r.measure(0, 'slide')
    const f = s.run(0)
    expect(f.length).toBeGreaterThan(10)
    expect(Math.max(...steps([H, ...f.map(x => x.room)]))).toBeLessThan(H / 5)
    expect(s.room()).toBeNull()
  })

  it('closes over the last card\'s withdraw, from its first frame to its last, on that withdraw\'s progress', () => {
    const s = setup()
    s.r.measure(H, 'slide')
    s.r.leave(H, LAST_WITHDRAW)
    const f = s.run(H)
    // Over the withdraw itself, not the tray's own 300 ms exit after it: no frame holds a room the faded tray left.
    expect(f.length).toBeLessThanOrEqual(Math.ceil(WITHDRAW_MS / FRAME) + 1)
    expect(f.length).toBeGreaterThanOrEqual(Math.floor(WITHDRAW_MS / FRAME) - 1)
    const rooms = [H, ...f.map(x => x.room)]
    expect(rooms[1]).toBeLessThan(H - 0.5)
    expect(Math.max(...steps(rooms))).toBeLessThan(H / 5)
    // Its room on each frame is what the withdraw's progress leaves of it.
    for (let i = 0; i < f.length; i++) expect(f[i].room).toBeCloseTo(H * (1 - LAST_WITHDRAW.ease(Math.min(1, ((i + 1) * FRAME) / WITHDRAW_MS))), 1)
  })

  it('a dock that comes back while it goes is taken over from where its room is', () => {
    const s = setup()
    s.r.measure(H, 'slide')
    s.r.leave(H)
    for (let i = 0; i < 6; i++) s.step()
    const mid = s.room() as number
    s.r.stay()
    expect(s.room()).toBeCloseTo(mid, 5)
    const f = s.run(H)
    expect(Math.max(...steps([mid, ...f.map(x => x.room)]))).toBeLessThan(H / 5)
    expect(s.room()).toBeNull()
  })

  it.each([['a computer', computerPace], ['a phone', phonePace]] as const)('closes under a dock drawn on its way to its icon on %s: no drop, and with it in every frame', (_page, pace) => {
    const s = setup(), { ms, curve } = pace(false)
    s.r.fly = pace
    s.r.measure(H, 'slide')
    s.r.measure(46, 'fly')
    const f = s.run(46)
    expect(f.length).toBe(Math.ceil(ms / FRAME - 1e-9))
    expect(f.every(x => x.top === 46)).toBe(true)
    f.slice(0, -1).forEach((x, i) => { expect(x.room).toBeCloseTo(H + (46 - H) * curve(((i + 1) * FRAME) / ms), 1) })
  })

  it('reduced motion takes every change at once', () => {
    const s = setup(true)
    s.r.measure(0, 'slide')
    s.r.measure(H, 'slide')
    expect(s.room()).toBeNull()
    expect(s.pending()).toBe(0)
    s.r.leave(H)
    expect(s.room()).toBe(0)
    s.r.measure(0, 'slide')
    expect(s.room()).toBeNull()
  })
})
