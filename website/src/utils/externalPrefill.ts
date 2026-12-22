import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Sessions whose composer text came from an external `/chat?new=1&prefill=` or
 * `/chat?sid=<key>&prefill=` link.
 *
 * Whoever opened the link chose that text, so sending it asks the person to
 * review it first. The mark belongs to the session and its draft: it survives
 * edits and switching away and back, and ends only when the composer is empty
 * or the person confirms the send. A memory mode switch copies it to the
 * replacement session. It is saved with the draft (`chatDrafts`), so a reload or
 * another window that restores the draft restores the mark too.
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

/** The mark of a saved draft, back with the draft. No notice: a draft load can run
 *  while the page renders, and the page reads the mark as it renders. */
export function restoreExternalPrefill(slotKey: string): void {
  marked.add(slotKey)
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
/** A mounted review dialog. Returns true when it took the held send (the slot is the one it shows). */
type Reviewer = (slotKey: string, run: () => unknown, text: string) => boolean
// Every mounted dialog, newest last. Two chat pages can be mounted at once (an app
// page's embedded chat and the routed one), so each takes only a send for the slot
// it shows and each removes only its own.
const reviewers: Reviewer[] = []
// The slot and the exact text the person confirmed; a send passes only with both.
let confirmed: { slot: string; text: string } | null = null

/** Registers a mounted review dialog; the newest one showing the slot asks. Returns its removal. */
export function addExternalPrefillReviewer(next: Reviewer): () => void {
  reviewers.push(next)
  return () => {
    const at = reviewers.lastIndexOf(next)
    if (at >= 0) reviewers.splice(at, 1)
  }
}

export function passExternalPrefillReview(slots: readonly (string | null)[], run: () => unknown, text = ''): boolean {
  const slot = slots.find(s => s !== null && marked.has(s)) ?? null
  if (slot === null) return true
  // A confirmed send passes only with the text the dialog showed; text that changed
  // under the open dialog (dictation, a widget) is held and asked again.
  if (confirmed !== null && confirmed.slot === slot && confirmed.text === text) return true
  // With no mounted dialog showing this slot, the send is refused rather than sent unreviewed.
  for (let at = reviewers.length - 1; at >= 0; at--) if (reviewers[at](slot, run, text)) break
  return false
}

/** Run `run` as the confirmed send of `text` for `slotKey`: its synchronous review
 *  check passes only while the composer still holds that text. */
export function runConfirmedExternalPrefill<T>(slotKey: string, run: () => T, text: string): T {
  confirmed = { slot: slotKey, text }
  try { return run() } finally { confirmed = null }
}

export function __resetExternalPrefillForTests(): void {
  marked.clear()
  externalPending = null
  confirmed = null
  emit()
}
registerModuleStateReset(__resetExternalPrefillForTests)
