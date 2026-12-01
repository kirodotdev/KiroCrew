import { useCallback, useSyncExternalStore } from 'react'
import type { ElicitationDraft } from './ElicitationCard'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/**
 * Unsent answers to a pending MCP elicitation card, kept per ask for the life
 * of the page.
 *
 * The card's form used to live in the component's own state, so anything that
 * remounted the transcript row emptied it while the ask was still waiting:
 * switching to another session and back is the reproduced case, and a
 * virtualised or regrouped row unmounts for the same reason. The person's
 * typed note and picked options were gone without a word. This store is the
 * memory that outlives the mount, subscribable so every mounted copy of the
 * card re-renders on each write.
 *
 * Keyed by slot AND the row's delivery identity (`mid`), never the ACP request
 * id alone: a backend may reuse a request id for a later ask, and two sessions
 * may each hold an ask with the same id. An entry is dropped once the gateway
 * accepts any answer (Submit, Decline or Close) and when the card is drawn
 * resolved; a failed answer leaves it, so the person can retry.
 *
 * In memory on purpose, like the Side Chat drafts: an answer may hold
 * something the person would not want written to localStorage, and the ask it
 * belongs to does not outlive the turn anyway.
 */

/** How many unanswered drafts one page keeps. An ask that ends while its card
 *  is never drawn again (its session closed) leaves its entry behind; past
 *  this many, the oldest goes. */
export const ELICITATION_DRAFT_LIMIT = 64

const drafts = new Map<string, ElicitationDraft>()
const listeners = new Set<() => void>()
registerModuleStateReset(() => drafts.clear())

function notify(): void {
  for (const cb of listeners) cb()
}

/** The store key for one ask, or null when the card cannot name it (an embed
 *  with no slot, or a row without its delivery identity): such a card cannot
 *  send an answer either, so it keeps a draft of its own. */
export function elicitationDraftKey(slot: string | null, mid: string): string | null {
  return slot && mid ? JSON.stringify([slot, mid]) : null
}

export function readElicitationDraft(key: string): ElicitationDraft | undefined {
  return drafts.get(key)
}

export function writeElicitationDraft(key: string, draft: ElicitationDraft): void {
  if (drafts.get(key) === draft) return
  drafts.delete(key)
  drafts.set(key, draft)
  while (drafts.size > ELICITATION_DRAFT_LIMIT) {
    const oldest = drafts.keys().next().value
    if (oldest === undefined) break
    drafts.delete(oldest)
  }
  notify()
}

export function clearElicitationDraft(key: string): void {
  if (drafts.delete(key)) notify()
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}

/** The stored draft for `key`, or undefined when nothing was typed yet. */
export function useElicitationDraft(key: string): ElicitationDraft | undefined {
  const get = useCallback(() => drafts.get(key), [key])
  return useSyncExternalStore(subscribe, get, get)
}

/** Test seam: forget every draft. */
export function clearElicitationDrafts(): void {
  drafts.clear()
  notify()
}
