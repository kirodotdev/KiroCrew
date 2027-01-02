/**
 * The curve the phone's keyboard moves on: a spring that never overshoots.
 * Position and speed are known at any time, so a motion that turns round halfway
 * carries on from where it is, at the speed it has.
 */
export interface Spring { from: number; to: number; velocity: number; rate: number }

/** Where the spring is after `ms`. */
export function springAt({ from, to, velocity, rate }: Spring, ms: number): number {
  const t = Math.max(0, ms) / 1000
  const away = from - to
  return to + (away + (velocity + rate * away) * t) * Math.exp(-rate * t)
}

/** How fast it moves after `ms`, in px per second. */
export function springVelocity({ from, to, velocity, rate }: Spring, ms: number): number {
  const t = Math.max(0, ms) / 1000
  return (velocity - rate * (velocity + rate * (from - to)) * t) * Math.exp(-rate * t)
}

export const FRAME_MS = 1000 / 60
const LONGEST_MS = 800

/** One position of `way` per 60 Hz frame, none above `most`, from the start until it is within half a pixel of its end `to`. */
export function springFrames(way: (ms: number) => number, to: number, most: number): { positions: number[]; duration: number } {
  const end = Math.min(most, to)
  let previous = way(0)
  const positions = [Math.min(most, previous)]
  for (let ms = FRAME_MS; ms < LONGEST_MS; ms += FRAME_MS) {
    const at = way(ms)
    const falling = at < previous
    if (Math.abs(Math.min(most, at) - end) < 0.5 && (Math.abs(at - previous) < 0.5 || (at >= most && !falling))) break
    positions.push(Math.min(most, at))
    previous = at
  }
  positions.push(end)
  return { positions, duration: (positions.length - 1) * FRAME_MS }
}

const CATCH_UP_MS = 120

/**
 * A way up that is first drawn when the keyboard has been moving for `ms`: from rest, and never one
 * step for all of what it missed. It makes up for that on the way, over `CATCH_UP_MS`.
 */
export function joining(spring: Spring, rest: number, ms: number): (at: number) => number {
  const missed = rest - Math.min(rest, springAt(spring, ms))
  return at => {
    const left = 1 - Math.min(1, at / CATCH_UP_MS)
    return springAt(spring, ms + at) + missed * left * left
  }
}

/** The page shows what is drawn now this much later: until then a way up goes on as it was. */
const SEEN_MS = 2 * FRAME_MS
const TURN_OVER_MS = 100

/** From one way up to another, for a keyboard found to have set off at another time: no step for the difference, and never back down. `ms` counts from now. */
export function turnedOver(was: (ms: number) => number, to: (ms: number) => number): (ms: number) => number {
  const at = (ms: number) => {
    const u = Math.min(1, Math.max(0, (ms - SEEN_MS) / TURN_OVER_MS)), left = 1 - u * u * (3 - 2 * u)
    return to(ms) + (was(ms) - to(ms)) * left
  }
  // `at` is asked for from its start on; the smallest so far keeps a way that waits for the other one from going back.
  return ms => {
    let least = at(0)
    for (let t = FRAME_MS / 2; t < Math.min(ms, SEEN_MS + TURN_OVER_MS); t += FRAME_MS / 2) least = Math.min(least, at(t))
    return Math.min(least, at(Math.max(0, ms)))
  }
}

// The first frames a way up is seen in are on the keyboard. Those after them were seen ahead of it on a phone, most of them by less than a frame.
// Any later than this, and the ones that were not ahead would be covered by more than a few px.
const EASES_MS = 60
const EASES_BY_MS = 10

/** `way`, the keyboard's own way up, for what stands on it: with it as it sets off, then up to `EASES_BY_MS` behind. */
export function easing(way: (ms: number) => number): (ms: number) => number {
  const at = turnedOver(ms => way(EASES_MS - SEEN_MS + ms), ms => way(EASES_MS - SEEN_MS + ms - EASES_BY_MS))
  return ms => (ms <= EASES_MS ? way(ms) : at(ms - EASES_MS + SEEN_MS))
}

/**
 * How far from its resting place something stands on a keyboard `k` px above it, which goes on
 * `below` px under it. It would stop dead as the keyboard goes past. Instead it slows down over
 * the last `below` px and rests as the keyboard does, never lower than the keyboard's top edge.
 */
export function landing(k: number, below: number): number {
  if (k >= below) return Math.max(0, k)
  return k <= -below ? 0 : (k + below) ** 2 / (4 * below)
}

// A way down that is behind its keyboard is there this long after it is first seen to move, or a frame sooner when the page
// has its height back: most of it at once, then less in each frame. Smaller first steps left it standing far over the keyboard for four frames, which looked worse on a phone.
const CHASE_MS = 7 * FRAME_MS
/** Going away, the keyboard has been moving this long when the page gets its height back. */
export const BACK_LAG_MS = 60
// Two frames further apart than this had a stop between them, and tell nothing of how often the phone draws.
const STOP_MS = 45
// The times of two frames are told in whole milliseconds, so one can look this much longer.
const FRAME_SPARE = 1.06

/**
 * The way down on a keyboard that goes, as distances from the resting place, asked for frame by frame.
 *
 * The phone shows no new picture of the page as its keyboard sets off, whether the page draws or not. So it
 * stays where it is until the page has its height back (`back`), which is when the phone shows it again.
 * It is behind the keyboard by then, as it is after any other stop on the way, and goes after it on one short
 * curve until it is there or has caught up. That curve goes by the frames drawn and not by the clock: the first
 * ones after a stop come late and close together, and by the clock they would be a long, a short and a long step.
 */
export class Descent {
  /** The distance last drawn. */
  last: number
  private drawnAt = -Infinity
  /** The last few times between two frames. */
  private gaps: number[] = []
  private most = Infinity
  /** It goes after the keyboard *from* here, and has done so for *spent* ms, *each* a frame. */
  private chase?: { from: number; spent: number; each: number }
  private readonly spring: Spring
  private readonly fastest: number

  /**
   * The keyboard sets off at `starts`; this is `from` px away and changing by `velocity` px per second.
   * It waits until the page is `back`, for `still` ms at most.
   */
  constructor(private starts: number, from: number, velocity: number, readonly below: number, rate: number, private still = 0, private back?: () => boolean) {
    this.last = from
    // The keyboard's place that `landing` turns into `from`, and its speed there.
    const slows = from < below
    const k = slows ? 2 * Math.sqrt(below * from) - below : from
    const slope = slows ? (k + below) / (2 * below) : 1
    this.spring = { from: k, to: -below, velocity: slope > 0 ? velocity / slope : 0, rate }
    let fastest = 0
    for (let ms = 0; ms < LONGEST_MS; ms += FRAME_MS) fastest = Math.max(fastest, this.stands(ms) - this.stands(ms + FRAME_MS))
    this.fastest = fastest * FRAME_SPARE
  }

  private stands(ms: number): number { return landing(springAt(this.spring, ms), this.below) }

  /** How high the keyboard is at `now`, and how fast that changes. */
  keyboard(now: number): { at: number; velocity: number } {
    return { at: springAt(this.spring, now - this.starts), velocity: springVelocity(this.spring, now - this.starts) }
  }

  /** How long the phone shows one frame: the middle one of the last few, as one that comes late makes the next one short. Fewer than four of them can only tell of a slower phone: two can be short by then. */
  private get frame(): number {
    const n = this.gaps.length, sorted = [...this.gaps].sort((a, b) => a - b)
    return n < 4 ? Math.max(FRAME_MS, sorted[(n - 1) >> 1] ?? 0) : sorted[n >> 1]
  }

  /** The distance at `now`, as far as is known by the last frame. Going after the keyboard it lands by its own curve, never lower than the keyboard's top edge. */
  private where(now: number): number {
    if (this.still) return this.last
    if (!this.chase) return Math.min(this.most, this.stands(now - this.starts))
    const on = Math.min(this.most, Math.max(0, springAt(this.spring, now - this.starts)))
    const gone = Math.min(1, (this.chase.spent + Math.min(now - this.drawnAt, this.chase.each)) / CHASE_MS)
    return Math.max(on, this.chase.from * (1 - gone) ** 3)
  }

  /** The distance to draw at `now`, asked for once a frame, and never between two. */
  at(now: number): number {
    const gap = now - this.drawnAt
    if (gap <= 0) return this.last
    if (gap < STOP_MS) this.gaps = [...this.gaps.slice(-4), gap]
    this.drawnAt = now
    if (this.still) {
      const back = !!this.back?.()
      if (now < this.starts + this.still && !back) return this.last
      // The page can have been told late that its field was left.
      if (back) this.starts = Math.min(this.starts, now - BACK_LAG_MS)
      this.still = 0
      // The keyboard is far ahead by then, so the first step is that of one frame more. `where` still ends it at the keyboard's top edge.
      this.chase = { from: this.last, spent: back ? FRAME_MS : 0, each: this.frame }
    } else if (!this.chase && this.last - this.where(now) > this.fastest) this.chase = { from: this.last, spent: 0, each: this.frame }
    if (this.chase) {
      // What is learned of the phone's frames on the way makes no later step longer.
      this.chase.each = Math.min(this.chase.each, this.frame)
      this.chase.spent += this.chase.each
    }
    this.last = this.where(now)
    // It has caught up while there is still a way to go: from here it is on the keyboard.
    if (this.chase && this.last > this.below && this.last <= springAt(this.spring, now - this.starts)) this.chase = undefined
    return this.last
  }

  velocity(now: number): number { return (this.where(now + 0.5) - this.where(now - 0.5)) * 1000 }

  /** The field was tapped again: it stays where it was last drawn until `until`, unless the keyboard turns it round first. */
  stay(until: number): void {
    this.still = until - this.starts
    this.back = undefined
  }

  /** The keyboard set off at `starts` after all. What is drawn never goes back up for it. */
  retime(starts: number): void {
    if (starts > this.starts) this.most = this.last
    this.starts = starts
  }
}
