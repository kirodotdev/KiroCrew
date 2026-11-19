/** Notes typed into an action card, kept outside any one component.
 *
 *  The stack unmounts on a session switch and the sidebar card on pointer
 *  leave, and a half-typed note must survive both. A draft also holds a copy of
 *  its ask, so when the agent clears the ask or the person's own message
 *  retires it, the window can keep the card on screen as closed and offer the
 *  note back for the composer instead of dropping it. */
import { useSyncExternalStore } from 'react'
import type { WaitingOnYouAsk } from '../../types'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

export interface WaitingDraft {
  slot: string
  incarnation?: string
  ask: WaitingOnYouAsk
  text: string
  /** Bumped on every edit, so a request can tell its own draft from a later one. */
  rev: number
}

const drafts = new Map<string, WaitingDraft>()
const listeners = new Set<() => void>()
const NO_DRAFTS: readonly WaitingDraft[] = Object.freeze([])
// Per-conversation snapshots, rebuilt only after a write, so
// `useSyncExternalStore` sees a stable value between writes.
let snapshots = new Map<string, readonly WaitingDraft[]>()
let draftConversations: ReadonlySet<string> | null = null
const NO_CONVERSATIONS: ReadonlySet<string> = Object.freeze(new Set<string>())

/** The client identity of one open conversation. `incarnation` changes when a
 * slot key is reused, but survives switching away and back to the same chat. */
export const waitingOnYouConversationKey = (slot: string, incarnation?: string) =>
  [slot, incarnation ?? ''].join('\u0000')

const keyOf = (slot: string, incarnation: string | undefined, askId: string) =>
  [waitingOnYouConversationKey(slot, incarnation), askId].join('\u0000')
let nextRev = 1

function emit(): void {
  snapshots = new Map()
  draftConversations = null
  for (const l of [...listeners]) l()
}

export function setWaitingDraft(slot: string, ask: WaitingOnYouAsk, text: string, incarnation?: string): void {
  const k = keyOf(slot, incarnation, ask.ask_id)
  if (text) drafts.set(k, { slot, incarnation, ask, text, rev: nextRev++ })
  else if (!drafts.delete(k)) return
  emit()
}

export function deleteWaitingDraft(slot: string, askId: string, incarnation?: string): void {
  if (drafts.delete(keyOf(slot, incarnation, askId))) emit()
}

/** The revision of a conversation's draft for one ask, or 0 when there is none. */
export function waitingDraftRevision(slot: string, askId: string, incarnation?: string): number {
  return drafts.get(keyOf(slot, incarnation, askId))?.rev ?? 0
}

/** Delete only the draft revision that started a request. Any later edit, even one
 *  that types the same text again, is a different revision and is kept. */
export function deleteWaitingDraftIfUnchanged(slot: string, askId: string, submittedRev: number, incarnation?: string): void {
  const k = keyOf(slot, incarnation, askId)
  if ((drafts.get(k)?.rev ?? 0) !== submittedRev) return
  if (drafts.delete(k)) emit()
}

export function waitingDraftText(slot: string, askId: string, incarnation?: string): string {
  return drafts.get(keyOf(slot, incarnation, askId))?.text ?? ''
}

function conversationDrafts(slot: string, incarnation?: string): readonly WaitingDraft[] {
  const conversation = waitingOnYouConversationKey(slot, incarnation)
  const cached = snapshots.get(conversation)
  if (cached) return cached
  const list = [...drafts.values()].filter(d => waitingOnYouConversationKey(d.slot, d.incarnation) === conversation)
  const value = list.length ? list : NO_DRAFTS
  snapshots.set(conversation, value)
  return value
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Every draft typed for one conversation's asks, live or since closed. */
export function useWaitingDrafts(slot: string | null, incarnation?: string): readonly WaitingDraft[] {
  return useSyncExternalStore(subscribe, () => (slot ? conversationDrafts(slot, incarnation) : NO_DRAFTS))
}

function conversationsWithDrafts(): ReadonlySet<string> {
  if (draftConversations) return draftConversations
  const found = new Set([...drafts.values()].map(d => waitingOnYouConversationKey(d.slot, d.incarnation)))
  draftConversations = found.size ? found : NO_CONVERSATIONS
  return draftConversations
}

/** The conversations holding a typed note, so a surface keeps their stack mounted. */
export function useConversationsWithWaitingDrafts(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, conversationsWithDrafts)
}

export function __resetWaitingDraftsForTests(): void {
  drafts.clear()
  emit()
}
registerModuleStateReset(__resetWaitingDraftsForTests)
