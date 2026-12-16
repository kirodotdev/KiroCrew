import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Sessions whose composer text came from an external `/chat?new=1&prefill=` link.
 *
 * Whoever opened the link chose that text, so sending it asks the person to
 * review it first. The mark belongs to the session and its draft: it survives
 * edits and switching away and back, and ends only when the composer is empty
 * or the person confirms the send. A memory mode switch copies it to the
 * replacement session.
 */
const marked = new Set<string>()
const listeners = new Set<() => void>()

function emit(): void {
  for (const l of listeners) l()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function markExternalPrefill(slotKey: string): void {
  if (marked.has(slotKey)) return
  marked.add(slotKey)
  emit()
}

export function clearExternalPrefill(slotKey: string): void {
  if (marked.delete(slotKey)) emit()
}

/**
 * Copy the mark of `from` to `next` together with the draft text. The source keeps
 * its mark: its draft stays until the replacement session exists, and a session
 * key is never reused, so a mark left on a deleted session reaches nothing.
 */
export function copyExternalPrefill(from: string, next: string): void {
  if (!marked.has(from) || marked.has(next)) return
  marked.add(next)
  emit()
}

export function isExternalPrefill(slotKey: string | null): boolean {
  return slotKey !== null && marked.has(slotKey)
}

/**
 * Text staged through the in-memory `pendingInput` fallback (storage refused the
 * prefill write). `pendingInput` seeds whichever chat is active, so the mark is
 * applied by the intake that seeds it, to the chat that receives the text.
 */
let externalPending: string | null = null

export function stageExternalPendingInput(text: string): void {
  externalPending = text
}

/** True once, for the text staged by `stageExternalPendingInput`. */
export function takeExternalPendingInput(text: string): boolean {
  if (externalPending === null || externalPending !== text) return false
  externalPending = null
  return true
}

export function useExternalPrefill(slotKey: string | null): boolean {
  return useSyncExternalStore(subscribe, () => slotKey !== null && marked.has(slotKey), () => false)
}

/**
 * The one check every send that consumes the composer makes (`send()` and
 * `steer()` in the chat page): while the session is marked, the send is handed
 * to the review dialog instead of going out, and runs only once the person
 * presses Submit. Returns true when the send may go ahead.
 */
/** A mounted review dialog. Returns true when it took the held send (the slot is its own). */
type Reviewer = (slotKey: string, run: () => unknown, text: string) => boolean
// A set, not one slot: a second chat (an app's ChatPanel) can mount beside the
// main one, and its unmount must not remove the main page's dialog.
const reviewers = new Set<Reviewer>()
let confirmedSlot: string | null = null

/** Register a review dialog; the returned function removes only this one. */
export function addExternalPrefillReviewer(next: Reviewer): () => void {
  reviewers.add(next)
  return () => { reviewers.delete(next) }
}

export function passExternalPrefillReview(slots: readonly (string | null)[], run: () => unknown, text = ''): boolean {
  const slot = slots.find(s => s !== null && marked.has(s)) ?? null
  if (slot === null || confirmedSlot === slot) return true
  // With no dialog mounted for this slot, the send is refused rather than sent unreviewed.
  for (const reviewer of reviewers) if (reviewer(slot, run, text)) break
  return false
}

/** Run `run` as the confirmed send for `slotKey`: its synchronous review check passes. */
export function runConfirmedExternalPrefill<T>(slotKey: string, run: () => T): T {
  confirmedSlot = slotKey
  try { return run() } finally { confirmedSlot = null }
}

export function __resetExternalPrefillForTests(): void {
  marked.clear()
  externalPending = null
  confirmedSlot = null
  emit()
}
registerModuleStateReset(__resetExternalPrefillForTests)
