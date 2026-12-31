import { describe, expect, it } from 'vitest'
import { PEEK_SCALE, SMALL_H } from './constants'
import { FACE_READS, FADE_STEP, at, boxHeight, carry, coverScale, look, mono, pathTo, phonePack, rowPack, sm, speed, stepped, type Path, type RowItem } from './motionFrame'
import { computerPace, letGoPace, phonePace, type Pace } from './pace'
import { phoneRow } from './openFit'

// The approved mock's property test, frame by frame at 60 Hz with no browser: a row
// of small cards, one open card at a time, random fast clicks; each click makes one card the one to
// grow and every other card in flight shrinks back, taken over from where it is and how fast it moves.
const GAP = 10, TILE = 164, BIG = 420, DUR = 300, FR = 1000 / 60, N = 9, AR = 1049

function lcg(seed: number) {
  let s = seed
  return () => (s = (s * 1103515245 + 12345) % 2147483648) / 2147483648
}

interface Card { path: Path | null; prevW: number; ty: { y0: number; y1: number; p: Path } | null; tyPrev: number | null }

function packRun(seed: number, runs: number, carry: (v: number, D: number) => number = (v, D) => mono(v, D, DUR)) {
  const rnd = lcg(seed)
  const fails = { O: [] as string[], N: [] as string[], G: [] as string[], T: [] as string[], E: [] as string[] }
  let takeovers = 0
  for (let run = 0; run < runs; run++) {
    const C: Card[] = Array.from({ length: N }, () => ({ path: null, prevW: TILE, ty: null, tyPrev: null }))
    const wAt = (c: Card, T: number) => (c.path ? at(c.path, T) : TILE)
    let open = -1
    const ev: [number, number][] = []
    for (let k = 0, t0 = 0, n = 4 + Math.floor(rnd() * 8); k < n; k++) { t0 += 16 + rnd() * 280; ev.push([t0, Math.floor(rnd() * N)]) }
    const end = ev[ev.length - 1][0] + DUR + 50
    for (let t = 0, ei = 0; t <= end; t += FR) {
      while (ei < ev.length && ev[ei][0] <= t) {
        const tgt = ev[ei++][1]
        if (tgt === open) continue
        open = tgt
        C.forEach((c, i) => {
          const w0 = wAt(c, t), w1 = i === open ? BIG : TILE
          if (Math.abs(w1 - w0) < 0.01 && !c.path) return
          const inFlight = !!c.path && t - c.path.t0 < DUR
          if (inFlight) takeovers++
          const v = inFlight && c.path ? speed(c.path, t) : 0
          // The path itself applies `mono`; *carry* stands in for it when the test takes it out.
          const p = pathTo(t, DUR, w0, w1, 0, sm)
          p.v = carry(v, w1 - w0)
          c.path = p
          c.ty = { y0: c.tyPrev ?? 0, y1: i === open ? -200 : 0, p }
        })
      }
      const it: RowItem[] = C.map((c, i) => ({ l: i === open ? 300 : 0, w: wAt(c, t), wT: TILE, trim: i !== open }))
      const P = rowPack(it, open < 0 ? 0 : open, GAP, { l: -1e9, r: AR })
      for (let i = 0; i + 1 < N; i++) {
        const g = P.x[i + 1] - (P.x[i] + P.w[i])
        if (Math.abs(g - GAP) > 1e-6) fails.O.push(`run ${run} t ${t.toFixed(0)} gap ${i}/${i + 1} ${g}`)
      }
      let grow = 0
      C.forEach((c, i) => {
        const w = it[i].w, p = c.path
        if (p) {
          if (w < Math.min(p.from, p.to) - 1e-6 || w > Math.max(p.from, p.to) + 1e-6) fails.N.push(`run ${run} card ${i} w ${w.toFixed(2)} outside [${p.from.toFixed(1)}, ${p.to.toFixed(1)}]`)
          const ty = c.ty as NonNullable<Card['ty']>
          const u = Math.min(1, Math.max(0, (t - p.t0) / DUR)), y = ty.y0 + (ty.y1 - ty.y0) * sm(u)
          if (c.tyPrev != null && ty.p === p && (y - c.tyPrev) * (ty.y1 - ty.y0) < -1e-9) fails.T.push(`run ${run} card ${i} title went back`)
          c.tyPrev = y
        }
        if (w > c.prevW + 0.3) grow++
        c.prevW = w
        if (i !== open && P.w[i] > TILE + 1e-6 && P.x[i] + P.w[i] > AR + 1e-6) fails.E.push(`run ${run} card ${i} cut by the row's end`)
      })
      if (grow > 1) fails.G.push(`run ${run} t ${t.toFixed(0)} ${grow} cards grow`)
    }
  }
  return { fails, takeovers }
}

describe('the row under random fast clicks, every 60 Hz frame (the mock\'s property test)', () => {
  it.each([1, 7])('seed %i: equal gaps, no overshoot, one card grows at a time, titles move one way, nothing cut', seed => {
    const { fails, takeovers } = packRun(seed, 500)
    expect(takeovers).toBeGreaterThan(100)
    for (const k of ['O', 'N', 'G', 'T', 'E'] as const) expect(fails[k].slice(0, 3), k).toEqual([])
  })

  it('fails without the take-over speed rule, so the test can see the defect it guards', () => {
    const { fails } = packRun(1, 500, v => v)
    expect(fails.N.length + fails.G.length).toBeGreaterThan(0)
  })
})

describe('rowPack: one anchor, every other card one gap from its neighbour', () => {
  const A = { l: 0, r: 730 }
  it('never overlaps and keeps the gap when it narrows a closing card at the row\'s end', () => {
    const it: RowItem[] = [{ w: 164 }, { w: 300, l: 120 }, { w: 380, wT: 164, trim: true }, { w: 164 }]
    const P = rowPack(it, 1, GAP, A)
    expect(P.x[2] + P.w[2]).toBeLessThanOrEqual(A.r + 1e-9)
    expect(P.w[2]).toBeGreaterThanOrEqual(164)
    for (let i = 0; i + 1 < it.length; i++) expect(P.x[i + 1] - (P.x[i] + P.w[i])).toBeCloseTo(GAP, 9)
  })

  it('narrows the open card beside the anchor at the end it may reach, so the row never cuts it (mock cutcheck C)', () => {
    // A switch to the small card just past the row's right end: the old card is the anchor, the new one grows beside it.
    for (let oldW = 420; oldW >= 164; oldW -= 16) {
      const it: RowItem[] = [{ w: oldW, l: 730 - 164 - GAP - oldW + 40 }, { w: 420 - (oldW - 164), wT: 164, nb: true, lim: A.r, limL: A.l }]
      const P = rowPack(it, 0, GAP, A)
      if (P.w[1] > 178) expect(P.x[1] + P.w[1]).toBeLessThanOrEqual(A.r + 1)
      expect(P.x[1] - (P.x[0] + P.w[0])).toBeCloseTo(GAP, 9)
      expect(P.w[1]).toBeGreaterThanOrEqual(164)
    }
  })
})

describe('a take-over path (mock mono and phMono)', () => {
  it('keeps a speed toward the end, capped at three times the distance, and drops one away from it', () => {
    expect(mono(0.5, 100, 300)).toBe(0.5)
    expect(mono(5, 100, 300)).toBeCloseTo(1, 9)
    expect(mono(-0.5, 100, 300)).toBe(0)
  })

  it.each([[0.9], [0.3], [0], [-0.4]])('with speed %f it moves one way from where it is to its end (the mock\'s rule)', v => {
    const p = pathTo(0, 300, 200, 420, v)
    let prev = at(p, 0)
    expect(prev).toBe(200)
    for (let t = 16; t <= 320; t += 16) { const x = at(p, t); expect(x).toBeGreaterThanOrEqual(prev - 1e-9); expect(x).toBeLessThanOrEqual(420 + 1e-9); prev = x }
    expect(at(p, 300)).toBeCloseTo(420, 9)
    // It goes on at the speed it had (when kept), so nothing steps at the take-over.
    if (v > 0) expect(speed(p, 0.5)).toBeCloseTo(mono(v, 220, 300), 1)
  })
})

describe('the phone row: card, edges and gaps a share of the width, at 360, 390 and 430', () => {
  it.each([360, 390, 430])('at %i px the open card is 86%% wide and both edges are equal', W => {
    const g = phoneRow(W)
    const items = [{ w: g.card, s: PEEK_SCALE }, { w: g.card, s: 1, c: W / 2 }, { w: g.card, s: PEEK_SCALE }]
    const C = phonePack(items, 1, g.gap)
    const left = C[0] + (g.card * PEEK_SCALE) / 2, right = W - (C[2] - (g.card * PEEK_SCALE) / 2)
    expect(left).toBeCloseTo(g.peek, 6)
    expect(right).toBeCloseTo(g.peek, 6)
    expect(g.card / W).toBeCloseTo(0.86, 9)
  })

  it('keeps every gap the row\'s gap in a sideways switch with random scales', () => {
    const rnd = lcg(3), g = phoneRow(390)
    for (let k = 0; k < 200; k++) {
      const items = Array.from({ length: 6 }, () => ({ w: g.card, s: PEEK_SCALE + rnd() * (1 - PEEK_SCALE) }))
      const a = Math.floor(rnd() * 6)
      Object.assign(items[a], { c: rnd() * 390 })
      const C = phonePack(items, a, g.gap)
      for (let i = 0; i + 1 < 6; i++) expect(C[i + 1] - (items[i + 1].w * items[i + 1].s) / 2 - (C[i] + (items[i].w * items[i].s) / 2)).toBeCloseTo(g.gap, 9)
    }
  })
})

describe('a card\'s cross-fade (rule M, owner ruling 12-15)', () => {
  const PACES = [['a phone', phonePace], ['a computer', computerPace]] as const
  const way = (p: Pace, t: number) => p.curve(Math.min(1, t / p.ms))
  it.each(PACES.flatMap(([on, of]) => [[on, true, of(true)], [on, false, of(false)]] as const))('on %s, opening %s: smooth, the old words first, the new ones whole as the card arrives', (_on, opening, p) => {
    const c0 = opening ? 0 : 1, f0 = opening ? 1 : 0
    let prev = look(opening, c0, f0, 0, null, 0), oldDone = 1, newDone = 1
    for (let t = 16; t <= p.ms + 16; t += 16) {
      const k = Math.min(1, t / p.ms), now = look(opening, c0, f0, way(p, t), prev, 16)
      expect(Math.abs(now.content - prev.content)).toBeLessThanOrEqual(FADE_STEP + 1e-9)
      expect(Math.abs(now.face - prev.face)).toBeLessThanOrEqual(FADE_STEP + 1e-9)
      const oldL = opening ? now.face : now.content, newL = opening ? now.content : now.face
      if (oldL <= 0.001 && oldDone === 1) oldDone = k
      if (newL >= 0.999 && newDone === 1) newDone = k
      // Never behind the card once they can be read, but for the quarter a frame they may come at.
      if (oldL <= FACE_READS && (opening ? prev.face : prev.content) <= FACE_READS) expect(newL).toBeGreaterThanOrEqual(Math.min(way(p, t), (opening ? prev.content : prev.face) + FADE_STEP) - 1e-9)
      prev = now
    }
    expect(opening ? prev.content : prev.face).toBe(1)
    expect(oldDone).toBeLessThan(newDone)
  })

  it.each(PACES.flatMap(([on, of]) => [0, 1, 3, 5, 8, 12].flatMap(k => [[on, 'opens', true, k, of] as const, [on, 'closes', false, k, of] as const])))('on %s, a card that %s (%s), taking over the other after %i frames, never shows its small and its open text both readable, and never the title alone', (_on, _n, opening, k, of) => {
    // Readable: an opacity over FACE_READS. A take-over starts from the look the motion it takes
    // over drew (`m.drawn`), as the row does.
    const dt = 1000 / 60, back = of(!opening), p = of(opening)
    // No take-over: the card starts at rest on the face it leaves (small for an open, open for a close).
    let prev = k ? look(!opening, opening ? 1 : 0, opening ? 0 : 1, 0, null, 0) : { content: opening ? 0 : 1, face: opening ? 1 : 0 }
    for (let j = 1; j <= k; j++) prev = look(!opening, opening ? 1 : 0, opening ? 0 : 1, way(back, j * dt), prev, dt)
    const c0 = prev.content, f0 = prev.face
    const both: string[] = []
    let none = 0
    // The take-over's own first frame (t 0) is drawn too.
    for (let t = 0; t <= p.ms + 17; t += dt) {
      const now = look(opening, c0, f0, way(p, t), prev, dt)
      if (Math.min(now.content, now.face) > FACE_READS) both.push(`t${Math.round(t)} small ${now.face.toFixed(2)} open ${now.content.toFixed(2)}`)
      if (Math.max(now.content, now.face) <= FACE_READS) none++
      prev = now
    }
    expect(both).toEqual([])
    expect(none).toBe(0)
    expect(prev.content).toBe(opening ? 1 : 0)
    expect(prev.face).toBe(opening ? 0 : 1)
  })

  it('a take-over moves no opacity more than a quarter in a frame', () => {
    expect(stepped(1, 0, 16)).toBe(0.75)
    expect(stepped(0.2, 1, 33)).toBeCloseTo(0.7, 9)
    expect(stepped(null, 0.4, 0)).toBe(0.4)
  })
})

describe('a switch between a very tall and a very flat card (owner ruling 12-17)', () => {
  // The mock's tallest (509 px) and flattest (136 px) open cards, 420 px wide; a small card is 164 x 96.
  it.each([[509], [136]])('the box\'s height goes with its width on one progress, never below a small card (open height %i)', H => {
    let prev = boxHeight(0, H)
    expect(prev).toBe(SMALL_H)
    for (let v = 0.05; v <= 1.0001; v += 0.05) {
      const h = boxHeight(v, H)
      expect((h - prev) * (H - SMALL_H)).toBeGreaterThanOrEqual(-1e-9)
      expect(h).toBeGreaterThanOrEqual(Math.min(SMALL_H, H) - 1e-9)
      prev = h
    }
    expect(boxHeight(1, H)).toBe(H)
  })

  it.each([[509], [136]])('the content covers the box at every size: never squashed, no bare strip (open height %i)', H => {
    for (let v = 0; v <= 1.0001; v += 0.05) {
      const w = 164 + (420 - 164) * v, h = boxHeight(v, H), s = coverScale(w, h, 420, H)
      expect(420 * s).toBeGreaterThanOrEqual(w - 1e-9)
      expect(H * s).toBeGreaterThanOrEqual(h - 1e-9)
    }
    expect(coverScale(420, H, 420, H)).toBe(1)
  })
})

it('takes a finger\'s speed on to the drawer\'s curve: the same speed as it lets go, one way, never past its end', () => {
  for (const D of [30, 120, 280, 480]) for (const v of [0.05, 0.4, 1, 2, 4, 12]) {
    const { ms, curve } = letGoPace(-D, v), p = carry(pathTo(0, ms, -D, 0, 0, curve), v)
    const own = carry(pathTo(0, ms, -D, 0, 0, curve), 0), most = 2 * (at(own, 0.1) + D) / 0.1
    expect((at(p, 0.1) + D) / 0.1).toBeCloseTo(Math.min(v, most), 1)
    for (let t = 1, was = -D; t <= ms; t++) { const x = at(p, t); expect(x).toBeGreaterThanOrEqual(was - 1e-6); expect(x).toBeLessThanOrEqual(1e-6); was = x }
    expect(at(p, 70)).toBeCloseTo(at(own, 70), 6)
    expect(at(p, ms)).toBe(0)
  }
  // One away from the end is dropped.
  expect(carry(pathTo(0, 290, -100, 0), -1).kick).toBeUndefined()
})
