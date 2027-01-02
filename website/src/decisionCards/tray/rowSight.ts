/**
 * How much of a small card a phone's row draws, from how much of it is in view.
 *
 * Where the row rests, a card less than half in view is not drawn and any other is drawn whole. Between
 * two rests a card fades with its place, never on a clock: the one going out fades as the one coming
 * in shows, so a finger that stops halfway leaves both half drawn and the row is never empty.
 */
import { EDGE_FADE_PX } from './constants'

const clamp01 = (v: number) => Math.max(0, Math.min(1, v))

/** The share of a card's box *b* between *l* and *r*, 0 to 1. A box with no width counts as whole. */
export function inView(b: { left: number; right: number; width: number }, l: number, r: number): number {
  return b.width > 0 ? clamp01((Math.min(b.right, r) - Math.max(b.left, l)) / b.width) : 1
}

/** Kept between a rest's own share and where the fade begins. */
const CLEAR = 0.02
/** The least share of a card's width a fade runs over. */
const SPAN = 0.15

/** The opacity of a card with share *f* in view, in a row showing *view* px of cards *w* wide, *gap* apart. */
export function rowSight(view: number, w: number, gap: number): (f: number) => number {
  // What the cards about a snapped one show: the first or last card at the row's end, any other one
  // `EDGE_FADE_PX` in from it (the row's scroll padding). The right end is the left one's mirror.
  let lo = 0, hi = 1
  for (const x0 of [0, EDGE_FADE_PX]) {
    for (let k = -1; k <= Math.ceil(view / (w + gap)); k++) {
      const x = x0 + k * (w + gap), f = inView({ left: x, right: x + w, width: w }, 0, view)
      if (f < 0.5) lo = Math.max(lo, f)
      else hi = Math.min(hi, f)
    }
  }
  // The least the best-placed card shows, halfway between two: it has to be drawn there, whatever the rests ask.
  const mid = Math.min(1, (view - gap) / (2 * w))
  const from = Math.max(0, Math.min(lo + CLEAR, mid - SPAN)), to = Math.min(1, Math.max(hi, from + SPAN))
  return f => clamp01((f - from) / (to - from))
}
