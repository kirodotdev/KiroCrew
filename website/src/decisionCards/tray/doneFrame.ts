/**
 * One frame of an answered card's change to its done face (`doneIn`), *ms* after Send: the
 * old content's opacity and how much of the tick is drawn. The old content stays at its last
 * opacity until the tick shows, and goes on the frame it does, so no frame shows the card
 * with neither (a plate with no text and no tick).
 */
import { cubicBezier, easeIn } from 'framer-motion'
import { CONTENT_OUT_LAST, CONTENT_OUT_MS, EASE_TICK, TICK_DELAY_MS, TICK_DRAW_MS } from './constants'
import { win } from './flightPath'

const tickEase = cubicBezier(...EASE_TICK)
/**
 * The old content goes once the tick has this much of its stroke drawn: at less, the tick is a
 * dot and the card reads as empty for a frame (as the mock's check asks, 2%).
 */
export const TICK_SHOWN = 0.02

export function doneFrame(ms: number): { content: number; tick: number; tickShown: boolean } {
  const total = TICK_DELAY_MS + TICK_DRAW_MS
  const t = Math.min(total, Math.max(0, ms))
  const tick = tickEase(win(t, TICK_DELAY_MS, total))
  const tickShown = tick > TICK_SHOWN
  // Eased in and still showing (`CONTENT_OUT_LAST`) until the tick takes over.
  const content = tickShown ? 0 : Math.max(CONTENT_OUT_LAST, 1 - easeIn(win(t, 0, CONTENT_OUT_MS)))
  return { content, tick, tickShown }
}
