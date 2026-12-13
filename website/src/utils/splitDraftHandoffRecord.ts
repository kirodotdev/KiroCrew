/** Split View's hand-off record (`pages/chat/page/splitDraftHandoff.ts`): the chat whose draft is in the pane store. */
import { safeGetSessionItem, safeRemoveSessionItem, safeSetSessionItem } from './safeStorage'
import { registerModuleStateReset } from '../lib/moduleStateReset'

export const SPLIT_DRAFT_HANDOFF_KEY = 'mc-split-draft-handoff'

/** This tab's record, read before storage: a followed record storage refused,
 *  or one held here only because the pane's copy is not on disk. */
let held: string | null = null
registerModuleStateReset(() => { held = null })

export function readSplitDraftHandoff(): string | null {
  return held ?? safeGetSessionItem(SPLIT_DRAFT_HANDOFF_KEY)
}

/** Record `slot`; false, and nothing recorded, when storage refuses it. */
export function recordSplitDraftHandoff(slot: string): boolean {
  return safeSetSessionItem(SPLIT_DRAFT_HANDOFF_KEY, slot)
}

/** Keep the record in this tab only (null drops it): a reload has none to act on. */
export function holdSplitDraftHandoff(slot: string | null): void {
  held = slot
  safeRemoveSessionItem(SPLIT_DRAFT_HANDOFF_KEY)
}

const PENDING_KEY = 'mc-split-draft-handoff-pending'

/** A hand-back whose save storage refused: `slot`'s pane copy stays for the next
 *  mount, which takes it while the page's stored text is still `base`. */
export function pendSplitDraftHandoff(slot: string, base: string): boolean {
  return safeSetSessionItem(PENDING_KEY, JSON.stringify({ ...readPending(), [slot]: base }))
}
function readPending(): Record<string, string> {
  try { const v: unknown = JSON.parse(safeGetSessionItem(PENDING_KEY) ?? '{}'); return v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, string> : {} } catch { return {} }
}
/** Every pending hand-back as `[slot, base]`, left in place. */
export function readPendingSplitDraftHandoffs(): [string, string][] {
  return Object.entries(readPending()).map(([slot, base]) => [slot, String(base)])
}
/** Take every pending hand-back as `[slot, base]`, or with `only`, that chat's alone. */
export function takePendingSplitDraftHandoffs(only?: string): [string, string][] {
  const all = readPending()
  const taken = Object.entries(all).filter(([slot]) => only === undefined || slot === only)
  for (const [slot] of taken) delete all[slot]
  if (Object.keys(all).length) safeSetSessionItem(PENDING_KEY, JSON.stringify(all))
  else safeRemoveSessionItem(PENDING_KEY)
  return taken.map(([slot, base]) => [slot, String(base)])
}

/** Told when a pane parks its composer on pagehide, which may run after the page's own listener. */
let onPaneParked: ((slot: string) => void) | null = null
export function watchPaneParks(fn: (slot: string) => void): () => void {
  onPaneParked = fn
  return () => { if (onPaneParked === fn) onPaneParked = null }
}
export function notePaneParked(slot: string): void { onPaneParked?.(slot) }

/** A pane's memory-mode switch parked its draft under the replacement `next`
 *  (called once it has): the hand-off of `from` then comes back from `next`. */
export function followSplitDraftHandoff(from: string, next: string): void {
  if (readSplitDraftHandoff() !== from) return
  // The draft moved whatever storage says, so this tab keeps the record too.
  held = next
  safeSetSessionItem(SPLIT_DRAFT_HANDOFF_KEY, next)
}
