/** The arithmetic behind `CardChart`: axes, values that share a pill, bars and clashes. */
import type { TimelineRow } from '../api/decisionCards'
import { fmtNumber } from '../i18n/format'

/** An axis from 0 past *top* on round steps, at most four of them. */
export function scaleAxis(top: number): { max: number; ticks: number[] } {
  const need = top * 1.05
  const unit = 10 ** Math.floor(Math.log10(need))
  const step = [0.1, 0.2, 0.25, 0.5, 1, 2, 5].map(m => m * unit).find(s => Math.ceil(need / s) <= 4) ?? need
  const n = Math.ceil(need / step)
  // A step such as 0.1 is not exact in binary: the ticks are rounded to what they say.
  const ticks = Array.from({ length: n + 1 }, (_, i) => Number((i * step).toPrecision(12)))
  return { max: ticks[n], ticks }
}

const DIGITS = 3
/**
 * How many decimals a scale's numbers are drawn with: three, and more when they would lie. Rounded, a reading over the
 * limit could read as the limit itself, a small one as 0, and a tick as another place on the axis.
 */
export function scaleDigits(limit: number, others: readonly number[], ticks: readonly number[]): number {
  const lies = (d: number) => {
    const at = (v: number) => Number(v.toFixed(d))
    return ticks.some(v => at(v) !== v) || at(limit) === 0 || others.some(v => (v !== limit && at(v) === at(limit)) || (v !== 0 && at(v) === 0))
  }
  let d = DIGITS
  while (d < 12 && lies(d)) d++
  return d
}
export const scaleNumber = (v: number, digits = DIGITS) => fmtNumber(v, { maximumFractionDigits: digits })

export interface ValueGroup { from: number; to: number; over: boolean; digits?: number }

/** The narrowest scale, in px: a phone's, and one in a card with little room (`CardChart`'s `NARROW`). */
export const ROOM = 270
export const LITTLE_ROOM = 150
/** What a pill says: one number, or both ends when they read differently. */
export function pillText(g: ValueGroup): string {
  const from = scaleNumber(g.from, g.digits), to = scaleNumber(g.to, g.digits)
  return from === to ? from : `${from}–${to}`
}
/** Its width, in px, from the text it draws. */
export const pillWidth = (g: ValueGroup) => pillText(g).length * 7.5 + 16
/** Whether pill *b* would touch *a*, on its left, where both are drawn: at their values, inside the scale. */
function touch(a: ValueGroup, b: ValueGroup, max: number, room: number): boolean {
  const mid = (g: ValueGroup) => Math.max(pillWidth(g) / 2, Math.min(room - pillWidth(g) / 2, ((g.from + g.to) / 2 / max) * room))
  return mid(b) - mid(a) < (pillWidth(a) + pillWidth(b)) / 2
}

/** Whether the last pill within the limit and the first one over it would cover each other. */
export function pillsMeet(groups: readonly ValueGroup[], max: number, room = ROOM): boolean {
  const i = groups.findIndex(g => g.over)
  return i > 0 && touch(groups[i - 1], groups[i], max, room)
}

/** The ticks whose number has room beside the last one's, which carries the unit (up to *unit* px). */
export function roomyTicks(ticks: readonly number[], unit: number, room = ROOM, digits = DIGITS): number[] {
  const chars = (v: number) => scaleNumber(v, digits).length
  const max = ticks[ticks.length - 1], end = room - chars(max) * 7.5 - unit
  return ticks.filter((v, i) => !i || v === max || (v / max) * room + chars(v) * 3.75 + 6 <= end)
}

/** The values in order, those whose pills would touch as one pill that names both ends.
 *  Values on two sides of the limit never share one. */
export function groupValues(values: readonly number[], limit: number, max: number, room = ROOM, digits?: number): ValueGroup[] {
  const out: ValueGroup[] = []
  for (const v of [...values].sort((a, b) => a - b)) {
    let g: ValueGroup = { from: v, to: v, over: v > limit, ...(digits ? { digits } : {}) }
    for (let last = out.at(-1); last && last.over === g.over; last = out.at(-1)) {
      if (last.to !== g.from && !touch(last, g, max, room)) break
      out.pop()
      g = { ...g, from: last.from }
    }
    out.push(g)
  }
  return out
}

const DAY = 1440
const mins = (t: string) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5))
const wrap = (m: number) => ((m % DAY) + DAY) % DAY
const clock = (m: number) => `${String(Math.floor(wrap(m) / 60)).padStart(2, '0')}:${String(wrap(m) % 60).padStart(2, '0')}`

export interface TimelineBar { row: number; move: boolean; clash: boolean; x: number; w: number }
export interface TimelineNote { kind: 'clash' | 'free'; move: boolean; at: string }
export interface TimelineLayout { bars: TimelineBar[]; ticks: { x: number; label: string }[]; notes: TimelineNote[] }

/**
 * The rows on one line of time. A `to` earlier than its `from` is the next day, so the times
 * are points on a 24-hour clock, and the line starts after the clock's longest empty stretch.
 * A row that moves keeps its length at `move_to`. A clash with a row that moves is marked on
 * that row alone; one between two rows that stay is marked on both, whatever else moves.
 */
export function layTimeline(rows: readonly TimelineRow[]): TimelineLayout {
  const raw = rows.flatMap((r, row) => {
    const start = mins(r.from), len = wrap(mins(r.to) - start)
    const own = { row, start, len, move: false }
    return r.move_to ? [own, { row, start: mins(r.move_to), len, move: true }] : [own]
  })
  let origin = raw[0].start, longest = -1
  for (const b of raw) {
    const end = wrap(b.start + b.len)
    if (raw.some(o => o !== b && wrap(end - o.start) < o.len)) continue
    const gap = Math.min(...raw.map(o => wrap(o.start - end) || DAY))
    if (gap > longest) { longest = gap; origin = wrap(end + gap) }
  }
  const placed = raw.map(b => { const a = wrap(b.start - origin); return { ...b, a, z: a + b.len } })
  const movers = new Set(placed.filter(b => b.move).map(b => b.row))
  // The clock is round: a bar that runs past the line's end meets one at its start.
  const meets = (p: typeof placed[number], q: typeof placed[number]) => [-DAY, 0, DAY].filter(d => p.a < q.z + d && q.a + d < p.z).map(d => Math.max(p.a, q.a + d))
  // A moved row meets another where that one will be: at its own `move_to`, when it moves too.
  // A row that stays is measured against the rows that stay: the move leaves their clash.
  const stands = (o: typeof placed[number], b: typeof placed[number]) => (b.move ? o.move || !movers.has(o.row) : movers.has(b.row) ? !o.move : !movers.has(o.row))
  // When each overlap of a bar starts: that is when it clashes, not when the bar starts.
  const clashes = placed.map(b => placed.flatMap(o => (o.row !== b.row && stands(o, b) ? meets(b, o) : [])).sort((x, y) => x - y))
  // Whole hours, with one hour of air on each side so no bar starts on the frame.
  const past = origin % 60
  const first = -past - 60
  const last = Math.ceil((Math.max(...placed.map(b => b.z)) + past) / 60) * 60 - past + 60
  const every = Math.max(1, Math.ceil((last - first) / 60 / 4)) * 60
  const share = (m: number) => ((m - first) / (last - first)) * 100
  const bars = placed.map((b, i) => ({ row: b.row, move: b.move, clash: clashes[i].length > 0, x: share(b.a), w: share(b.z) - share(b.a) }))
  const ticks = Array.from({ length: Math.floor((last - first) / every) + 1 }, (_, i) => ({ x: share(first + i * every), label: clock(origin + first + i * every) }))
  const notes: TimelineNote[] = []
  placed.forEach((b, i) => {
    const said: TimelineNote[] = clashes[i].map(a => ({ kind: 'clash', move: b.move, at: clock(origin + a) }))
    if (b.move && !said.length) said.push({ kind: 'free', move: true, at: clock(b.start) })
    for (const note of said) if (!notes.some(n => n.kind === note.kind && n.at === note.at && n.move === note.move)) notes.push(note)
  })
  return { bars, ticks, notes }
}
