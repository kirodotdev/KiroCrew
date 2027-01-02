/** A request to scroll a chat to one message once that chat is on screen.
 *
 *  Set by a surface that opens a chat from outside the chat page (Search all
 *  chats), and taken by the chat page's transcript jumps once the named slot is
 *  active and its window belongs to it. The page then pages back to the message
 *  with the same jump the pins and `?msg=` deep links use, and highlights it.
 *  In memory only: a reload drops a jump that was never taken. */
import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from './moduleStateReset'
import type { ChatMessage } from '../types'
import { clearScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { answersDecisionCard } from '../utils/decisionCardAnswer'

export interface MessageJumpTarget {
  /** The slot key the resume returned, which the chat page compares with its active slot. */
  slotKey: string
  /** The message's transcript `ts`; `''` for a Bot's chat's end, where a message that waits will stand. */
  ts: string
  /** The message's `meta.mid`, which tells apart two messages of one tick. */
  mid?: string
  /** Put in composer: once the message is loaded, its full text joins the
   *  chat's draft (a Bot's chat, from its Pins tab). */
  fill?: boolean
}

const listeners = new Set<() => void>()
let current: MessageJumpTarget | null = null

function emit() {
  for (const listener of listeners) listener()
}

export function requestMessageJump(target: MessageJumpTarget): void {
  // A chat that opens where its reader left it takes no scroll to its end until it is there.
  if (!target.ts) clearScrollAnchor(`pane:${target.slotKey}`)
  current = { ...target }
  emit()
}

/** Clears the request when it is still *target*; a newer request is kept. */
export function clearMessageJump(target: MessageJumpTarget | null): void {
  if (target === null || current === target) {
    current = null
    emit()
  }
}
registerModuleStateReset(() => clearMessageJump(null))

/** True while a jump for *slotKey* waits to be taken (a link to one of its messages). */
export function hasMessageJumpFor(slotKey: string): boolean {
  return current?.slotKey === slotKey
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function snapshot() {
  return current
}

export function usePendingMessageJump(): MessageJumpTarget | null {
  return useSyncExternalStore(subscribe, snapshot, snapshot)
}

/** The loaded row a `fill` jump (Put in composer) can fill the draft from: a
 *  message the person wrote, not a decision card's answer (as in the Sessions chat). */
export function composerRowFor(messages: readonly ChatMessage[], ts: string, mid?: string): ChatMessage | undefined {
  return messages.find(m => m.role === 'user' && !answersDecisionCard(m.meta)
    && (mid && typeof m.meta?.mid === 'string' ? m.meta.mid === mid : m.ts === ts))
}
