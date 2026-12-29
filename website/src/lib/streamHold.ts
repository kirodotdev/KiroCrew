/**
 * A hold on per-frame streaming flushes while a UI surface is animating or the
 * user types.
 *
 * WHY THIS EXISTS. The panel slides run on the compositor — `animateDrawer`
 * (hooks/useDrawerSwipe.ts) carries that rationale and the projection
 * precondition it rests on. This hold covers what the compositor cannot: the
 * work still on the main thread during a slide — the panel's own mount, tool
 * events, subagent status pushes — and the drag path, whose gesture-follow is
 * main-thread by nature. Starving those of their per-frame trigger is cheap
 * insurance on both paths.
 *
 * While a session streams, nearly all main-thread churn is the per-rAF stream
 * flush in `useWebSocket` (chunk / subagent-chunk / slot-activity buffers), which
 * dispatches into the store and re-renders ChatPage once per frame. Those
 * buffers already hold text between flushes, so deferring the flush costs
 * nothing but latency: this module is the shared clock that tells them to sit
 * out the slide. Nothing is ever dropped — a deferred flush delivers the whole
 * buffer when the hold lapses.
 *
 * Typing takes the same hold: every text edit on the page does
 * (hooks/websocket/streamBuffers.ts). A store update renders ChatPage
 * synchronously, so a key pressed during the render for a flush waits until
 * that render ends. On a slow CPU those renders fill most of each frame while
 * a reply streams, and most keys wait behind one. Held while the user types,
 * the flush lands about every 200 ms instead of on every frame, and the
 * smooth reveal re-renders less often too (hooks/useSmoothStream.ts).
 *
 * Deliberately a deadline, not a lock: every hold carries its own expiry, so an
 * animation that dies without releasing (a stopped tween, an unmounted page)
 * degrades to a short delay instead of a stuck firehose. `HOLD_MAX_MS` caps
 * hostile or buggy callers.
 */

import { registerModuleStateReset } from './moduleStateReset'

/** No single hold may exceed this. A slide is ~420ms; a full second of frozen
 *  transcript is already at the edge of what reads as "paused on purpose". */
const HOLD_MAX_MS = 1_000

/** The hold one text edit takes. A person typing presses a key
 *  every 100 to 300 ms, so the hold stays up while they type and lapses a
 *  quarter second after the last key. It is under the smooth reveal's 400 ms
 *  lag (hooks/useSmoothStream.ts), so the reveal does not run dry between two
 *  held flushes. */
export const TYPING_HOLD_MS = 250

let holdUntil = 0

const now = () =>
  typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()

/** Quiet the streaming flush pipelines for the next `ms` milliseconds.
 *  Extends an active hold, never shortens it. */
export function holdStreamingFlushes(ms: number): void {
  const deadline = now() + Math.max(0, Math.min(ms, HOLD_MAX_MS))
  if (deadline > holdUntil) holdUntil = deadline
}

/** The animation finished early (or was taken over): let flushes resume on the
 *  next frame instead of waiting out the deadline. */
export function releaseStreamingFlushes(): void {
  holdUntil = 0
}
registerModuleStateReset(releaseStreamingFlushes)

/** How much longer flushes should stay quiet, in ms. 0 = not held. */
export function streamingFlushHoldMs(): number {
  return Math.max(0, holdUntil - now())
}
