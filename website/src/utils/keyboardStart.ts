/**
 * When the keyboard a tap brings up sets off, told as early as a page can know.
 *
 * An iPhone brings its keyboard up in the same process that shows the page and hands out its frames. So from
 * the tap until the keyboard is about to move the page gets no frame, and the first one after that pause is
 * the first sign of it. How long the pause is differs from tap to tap. The page being laid out for the
 * keyboard comes some frames later, too late to set off by.
 */
import { FRAME_MS } from './keyboardSpring'

/** The first frame after the pause comes about this long before the keyboard moves. The page is laid out for it later, and puts right what this is off by. */
export const PAUSE_LEADS_MS = 24
/** Two frames this far apart had a pause between them, and not one frame lost. */
const PAUSE_MS = 35
/** A pause that ends this much before the last keyboard's time was another one. */
const EARLY_MS = 45
/** With no pause at all it is timed this much after the last keyboard: ahead of it, it would be seen to jump. */
const LEAD_SPARE_MS = 8

// The page laid out for a keyboard tells of its start once more. What is this near is left alone: any change to a slide
// that runs can cost the phone a frame. One timed by a frame is changed only for more than that frame is worth.
const LEAD_OFF_MS = 17
const SURE_OFF_MS = 28

/** When a keyboard set off that was taken to at `starts`, now that the page's layout says `began`. Undefined when that is near enough. */
export function startPutRight(starts: number, sure: boolean, began: number): number | undefined {
  if (Math.abs(starts - began) <= (sure ? SURE_OFF_MS : LEAD_OFF_MS)) return undefined
  // Neither sign is exact: a frame that told of it counts as much as the layout.
  return sure ? (starts + began) / 2 : began
}

/** What a frame at `now` tells, `last` being the one before it or the tap: when the keyboard sets off, and whether it was seen to (*sure*) or goes by the last one's `lead`. */
export function keyboardStart(now: number, last: number, tapped: number, lead: number): { starts: number; sure: boolean } | undefined {
  const starts = now + PAUSE_LEADS_MS
  if (now - last > PAUSE_MS) return starts - tapped >= lead - EARLY_MS ? { starts, sure: true } : undefined
  const due = tapped + lead + LEAD_SPARE_MS
  return now + FRAME_MS >= due ? { starts: due, sure: false } : undefined
}

/** Calls *tell* once, in the frame that tells. Returns the way to stop looking. */
export function watchKeyboardStart(tapped: number, lead: number, most: number, tell: (starts: number, sure: boolean) => void): () => void {
  let last = tapped
  const look = () => {
    const now = performance.now(), told = keyboardStart(now, last, tapped, lead)
    last = now
    if (told) tell(told.starts, told.sure)
    else if (now - tapped < most) frame = requestAnimationFrame(look)
  }
  let frame = requestAnimationFrame(look)
  return () => cancelAnimationFrame(frame)
}
