/**
 * Where the page draws each disc: the build's centres pushed apart at the radii
 * the page just read, so a disc that grew since its build (`_Slots.grow`) never
 * covers its neighbours. The push is the build's own `_separate`
 * (`memory_graph_layout.py`): the same operations in the same order on Float64,
 * so the page and Python give the same bits (`test/fixtures/discPack.json`,
 * pinned on both sides). Worked out when a picture is read (open, Refresh) and
 * kept with it; nothing else moves a disc.
 */

/** The rounds the build gives `_separate` when it settles its discs (`_settle_discs`). */
export const PACK_ROUNDS = 200
/** Rounds past PACK_ROUNDS while two rims still touch. Measured: 1,075 discs
 *  needed 207 and none touched at 1,000 (measure-report, 5N). */
export const PACK_MORE_ROUNDS = 1800

/** `memory_graph_layout._separate`: push discs apart until none is closer than
 *  `gap` to another, each overlap moving the two by their area, for at most
 *  `rounds` rounds. `cp` is (x0, y0, x1, y1, ...); a new array comes back. */
export function separate(cp0: Float64Array, rad: Float64Array, gap: number, rounds: number): Float64Array {
  return push(cp0, rad, gap, rounds, shares(rad))
}

/** How much of each overlap a disc gives way: `share[i * k + j]`, by area. */
function shares(rad: Float64Array): Float64Array {
  const k = rad.length
  const area = new Float64Array(k)
  for (let i = 0; i < k; i++) area[i] = rad[i] * rad[i] + 1e-9
  const share = new Float64Array(k * k)
  for (let i = 0; i < k; i++) for (let j = 0; j < k; j++) share[i * k + j] = area[j] / (area[i] + area[j])
  return share
}

/** `separate`'s rounds with its `share` worked out once by the caller. */
function push(cp0: Float64Array, rad: Float64Array, gap: number, rounds: number, share: Float64Array): Float64Array {
  const k = rad.length
  let cp = Float64Array.from(cp0)
  for (let r = 0; r < rounds; r++) {
    const next = new Float64Array(2 * k)
    let any = false
    for (let i = 0; i < k; i++) {
      const xi = cp[2 * i], yi = cp[2 * i + 1], ri = rad[i]
      let sx = 0, sy = 0
      for (let j = 0; j < k; j++) {
        const dx = xi - cp[2 * j], dy = yi - cp[2 * j + 1]
        const dist = Math.sqrt(dx * dx + dy * dy) + 1e-9
        let push = ri + rad[j] + gap - dist
        if (!(push > 0) || i === j) push = 0
        else any = true
        const w = push * share[i * k + j]
        // numpy's sum over the j axis adds in j order, from the first term.
        if (j === 0) { sx = (dx / dist) * w; sy = (dy / dist) * w } else { sx += (dx / dist) * w; sy += (dy / dist) * w }
      }
      next[2 * i] = xi + sx
      next[2 * i + 1] = yi + sy
    }
    // As `if not push.any(): break`, before the round's move.
    if (!any) break
    cp = next
  }
  return cp
}

/** The build's gap between discs: 0.35 of the median radius (`_pack`). */
export function gapOf(rad: Float64Array): number {
  const s = Float64Array.from(rad).sort()
  const n = s.length
  if (!n) return 0
  const median = n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2
  return median * 0.35
}

/** Whether any two rims overlap or meet (the distance as numpy's `sqrt(sum(d ** 2))`). */
export function touching(cp: Float64Array, rad: Float64Array): boolean {
  const k = rad.length
  for (let i = 0; i < k; i++) for (let j = i + 1; j < k; j++) {
    const dx = cp[2 * i] - cp[2 * j], dy = cp[2 * i + 1] - cp[2 * j + 1]
    if (Math.sqrt(dx * dx + dy * dy) <= rad[i] + rad[j]) return true
  }
  return false
}

/**
 * Each disc's shift from its build centre, (dx0, dy0, dx1, dy1, ...) in the
 * order of `discs`: PACK_ROUNDS rounds of `separate`, then one round at a time
 * while two rims touch, at most PACK_MORE_ROUNDS more. If rims still touch then,
 * every centre moves out from their mean by the one factor that clears the
 * closest pair, so nothing touches when it is drawn. Discs on one centre, which
 * no round can push apart, are first set a little apart (`apart`).
 */
export function discShifts(discs: readonly { x: number; y: number; r: number }[]): Float64Array {
  const k = discs.length
  const cp0 = new Float64Array(2 * k), rad = new Float64Array(k)
  discs.forEach((d, i) => { cp0[2 * i] = d.x; cp0[2 * i + 1] = d.y; rad[i] = d.r })
  const gap = gapOf(rad), share = shares(rad)
  let cp = push(apart(cp0, rad), rad, gap, PACK_ROUNDS, share)
  for (let extra = 0; extra < PACK_MORE_ROUNDS && touching(cp, rad); extra++) cp = push(cp, rad, gap, 1, share)
  if (touching(cp, rad)) cp = spreadApart(cp, rad)
  const out = new Float64Array(2 * k)
  for (let i = 0; i < 2 * k; i++) out[i] = cp[i] - cp0[i]
  return out
}

/** Each disc whose centre is another's moved a thousandth of their two radii
 *  along its own turn of the golden angle: an overlap on one point has no
 *  direction to push along. Every other centre stays, to the bit. */
function apart(cp0: Float64Array, rad: Float64Array): Float64Array {
  const k = rad.length
  const cp = Float64Array.from(cp0)
  const turn = Math.PI * (3 - Math.sqrt(5))
  for (let i = 1; i < k; i++) for (let j = 0; j < i; j++) {
    if (cp[2 * i] === cp[2 * j] && cp[2 * i + 1] === cp[2 * j + 1]) {
      const d = 1e-3 * Math.max(rad[i] + rad[j], 1e-9)
      cp[2 * i] += d * Math.cos(i * turn); cp[2 * i + 1] += d * Math.sin(i * turn)
      break
    }
  }
  return cp
}

/** Every centre moved out from their mean by the factor that clears the closest pair. */
function spreadApart(cp: Float64Array, rad: Float64Array): Float64Array {
  const k = rad.length
  let mx = 0, my = 0
  for (let i = 0; i < k; i++) { mx += cp[2 * i]; my += cp[2 * i + 1] }
  mx /= k; my /= k
  let f = 1
  for (let i = 0; i < k; i++) for (let j = i + 1; j < k; j++) {
    const d = Math.hypot(cp[2 * i] - cp[2 * j], cp[2 * i + 1] - cp[2 * j + 1])
    f = Math.max(f, (rad[i] + rad[j]) / Math.max(d, 1e-9) * (1 + 1e-9))
  }
  const out = new Float64Array(2 * k)
  for (let i = 0; i < k; i++) { out[2 * i] = mx + (cp[2 * i] - mx) * f; out[2 * i + 1] = my + (cp[2 * i + 1] - my) * f }
  return out
}
