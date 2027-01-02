/**
 * Open faces drawn ahead of the press, hidden, one card at a time while nothing moves.
 *
 * Mounting an open face costs most of the frame a press waits for, and a phone mounts the
 * faces of the cards beside it too. Drawn here first, the press only has to show them.
 * Waits while any card stands open, so no motion shares a frame with it.
 */
import { whenIdle } from '../../lib/whenIdle'

/** How long the tray must have been at rest first: past the longest motion that ends there. */
export const WARM_AFTER_MS = 500
/** The longest one card waits for an idle moment. */
const WARM_IDLE_MS = 200

const waiting = new Set<() => void>()
let held = 0
let cancel: (() => void) | null = null

function next(after: number): void {
  if (cancel || held || !waiting.size) return
  const timer = setTimeout(() => {
    cancel = whenIdle(() => {
      cancel = null
      const [draw] = waiting
      if (draw) { waiting.delete(draw); draw() }
      next(0)
    }, WARM_IDLE_MS)
  }, after)
  cancel = () => clearTimeout(timer)
}

/** Call *draw* on a turn of its own; returns the cancel. */
export function warmLater(draw: () => void): () => void {
  waiting.add(draw)
  next(WARM_AFTER_MS)
  return () => {
    waiting.delete(draw)
    if (waiting.size) return
    cancel?.()
    cancel = null
  }
}

/**
 * Call *draw* although a card stands open, once the row has been still as long as `warmLater` waits:
 * for the cards a key goes to next. Returns the cancel, for the caller to use when the row moves.
 */
export function warmBeside(draw: () => void): () => void {
  let drop = () => clearTimeout(timer)
  const timer = setTimeout(() => { drop = whenIdle(draw, WARM_IDLE_MS) }, WARM_AFTER_MS)
  return () => drop()
}

/** No face is drawn ahead until the returned release is called. */
export function holdWarm(): () => void {
  held += 1
  cancel?.()
  cancel = null
  return () => { held -= 1; next(WARM_AFTER_MS) }
}

const framed = new Set<() => void>()
let frame = 0

/** Call *draw* in a frame of its own: of several asked for together, one a frame. Returns the cancel. */
export function inOwnFrame(draw: () => void): () => void {
  framed.add(draw)
  const step = () => {
    const [one] = framed
    frame = 0
    if (!one) return
    framed.delete(one)
    one()
    if (framed.size) frame = requestAnimationFrame(step)
  }
  frame ||= requestAnimationFrame(step)
  return () => { framed.delete(draw) }
}
