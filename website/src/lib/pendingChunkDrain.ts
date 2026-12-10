/**
 * Synchronous drain of useWebSocket's pending chunk buffer, reachable from
 * outside the hook.
 *
 * WHY THIS EXISTS. Chat chunks are buffered in `useWebSocket` and flushed to
 * Redux once per animation frame. A mid-turn steer dispatched inside that
 * window (between buffer-in and flush-out) finds no streaming row in Redux, so
 * the pre-steer text later flushes BELOW the steer card, the steer echo's
 * finalize-on-steer finds nothing above the card to freeze, and post-steer
 * chunks concatenate onto the same streaming row. Every steer insertion site
 * drains this buffer first, so the trailing streaming row exists ABOVE the
 * card, the echo freezes it there, and the next chunk opens a fresh streaming
 * row below it.
 *
 * Same module-singleton shape as lib/streamHold.ts: the hook registers its
 * flush on mount, steer initiators call the drain without needing the hook
 * instance. With no hook mounted the drain is a no-op -- there is no buffer.
 */

import { registerModuleStateReset } from './moduleStateReset'

let drain: (() => void) | null = null

/** Register the hook's synchronous flush. Returns the unregister function
 *  (identity-guarded, so a stale unmount cannot drop a newer registration). */
export function registerPendingChunkDrain(fn: () => void): () => void {
  drain = fn
  return () => { if (drain === fn) drain = null }
}

/** Flush any buffered streaming chunks to Redux now. Call BEFORE dispatching a
 *  steer row, so the pre-steer text lands above it. */
export function drainPendingChunks(): void {
  drain?.()
}

/** Test seam: no drain registered, as at load. */
export function __resetPendingChunkDrainForTests(): void {
  drain = null
}
registerModuleStateReset(__resetPendingChunkDrainForTests)
