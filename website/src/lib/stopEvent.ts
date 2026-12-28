import type { ChatMessage } from '../types'

/**
 * True for the card the backend appends when a turn is stopped by the user.
 *
 * Two forms are load-bearing: the websocket path sets `kind` AND `meta.kind`,
 * while a transcript rehydrated from disk carries only the JSON-encoded `cls`
 * that `parse_cls_meta()` unpacks into `meta`. Lives in `lib/` rather than the
 * store so the protocol-layer scans can share the one definition instead of
 * re-checking half of it.
 */
export const isStopEvent = (m: ChatMessage): boolean =>
  m.kind === 'stop_event' || (m.meta as { kind?: string } | undefined)?.kind === 'stop_event'

/** A Stop card that settled as stopped ended the parent turn, which leaves
 *  any still-running subagent without its parent. `stop_failed_reset` ends it
 *  too: the cooperative cancel timed out and the slot was hard-reset. A
 *  declined Stop (`stop_declined_compacting`) and the in-flight `stopping`
 *  card leave the parent as it was. */
export function stopCardStoppedTurn(meta: ChatMessage['meta']): boolean {
  const s = meta?.state
  return s === 'stopped' || s === 'force_stopped' || s === 'stop_failed_reset'
}
