import { isChatPageSurface } from '../utils/channelOrigin'
import { registerModuleStateReset } from './moduleStateReset'

/**
 * The sessions this tab closed, newest last — what ⌘⇧T / Ctrl+Shift+T
 * (`reopen-chat`, #18969) walks back through, the way a browser reopens its
 * closed tabs.
 *
 * Only a USER close is recorded (the ⌘W chord, the sidebar ✕, the session
 * menus — see {@link rememberClosedSession}'s callers). A swap that retires one
 * tab for another (a memory-mode switch, resuming a history row into the
 * current tab), a bulk cleanup and an app tearing down its own agent session
 * all close slots too, and reopening one of those would resurrect something the
 * user never closed.
 *
 * Deliberately in memory and per tab: it is an undo for "I closed that by
 * accident", not a second History. A reload clears it, and History still finds
 * anything older.
 */
export interface ClosedSessionRef {
  /** Bare dashboard slot key, used (with `historyKey`) only to decide whether the tab is already open. */
  key: string
  /** Transcript session key, passed to the History resume endpoint; also what a reopened slot carries as `history_key`. */
  historyKey: string
  title: string
}

/** Enough for a run of accidental closes; History covers anything older. */
export const MAX_RECENTLY_CLOSED = 20

let closed: ClosedSessionRef[] = []
const closeOutcomes = new WeakMap<ClosedSessionRef, Promise<boolean>>()

/** The fields of a dashboard slot this module reads. */
export interface ClosableSlot {
  key: string
  /** The backend's `slot_history_key`: the transcript key the resume endpoint reads. */
  history_key?: string
  title?: string
  mode?: string
  surface?: string
}

/**
 * Record a session the user just closed. Ignored when it could not be reopened
 * from here: a session on a surface the chat page cannot show (a crew window,
 * an app's own surface) would "reopen" into a notice that it cannot be
 * displayed, and a slot without `history_key` names no transcript to resume.
 * The backend that serves this page sends `history_key` on every slot, so the
 * key is never guessed from the slot's other fields.
 *
 * Incognito and temporary sessions ARE recorded: their transcript is kept in
 * History for the user to reopen (docs/decisions/2026-09-25-incognito-and-
 * temporary-chats-keep-their-transcript.md), and a reopen record stays in this
 * tab's memory rather than becoming a derived artifact.
 *
 * A key already on the stack moves to the top, so a session closed, reopened
 * and closed again is reopened once, not twice.
 */
export function rememberClosedSession(slot: ClosableSlot | undefined): ClosedSessionRef | null {
  if (!slot?.key || !slot.history_key) return null
  if (!isChatPageSurface(slot.surface ?? slot.mode ?? '')) return null
  closed = closed.filter(r => r.key !== slot.key)
  const ref = { key: slot.key, historyKey: slot.history_key, title: slot.title || slot.key }
  closed.push(ref)
  if (closed.length > MAX_RECENTLY_CLOSED) closed = closed.slice(-MAX_RECENTLY_CLOSED)
  return ref
}

/** Associate a recorded entry with the close request that must settle before reopen. */
export function trackClosedSessionClose(ref: ClosedSessionRef | null, closeOutcome: Promise<boolean>): void {
  if (!ref) return
  closeOutcomes.set(ref, closeOutcome.catch(() => false))
}

/**
 * Wait until the close that created an entry has finished. Entries recorded by
 * older callers or tests have no pending close and are ready immediately.
 */
export function waitForClosedSession(ref: ClosedSessionRef): Promise<boolean> {
  return closeOutcomes.get(ref) ?? Promise.resolve(true)
}

/**
 * Put a popped entry back on top unchanged, for a reopen that failed. The entry
 * already carries its transcript key, so it is not re-derived from a slot.
 */
export function restoreClosedSession(ref: ClosedSessionRef): void {
  closed = closed.filter(r => r.key !== ref.key)
  closed.push(ref)
  if (closed.length > MAX_RECENTLY_CLOSED) closed = closed.slice(-MAX_RECENTLY_CLOSED)
}

/**
 * Whether a recorded close is open again in some slot. Given the whole entry,
 * not just its key: the History resume publishes under
 * `_normalize_slot_key(history_key)`, so a slot whose transcript key is not
 * `dashboard:<key>` (a channel-linked `chat-2`) comes back under a different
 * key than the one it was closed with, and only its `history_key` still
 * matches the entry.
 */
export type IsClosedSessionOpen = (ref: ClosedSessionRef) => boolean

/**
 * The open-slot check the shortcut uses: open when a slot has the entry's key
 * OR carries the entry's transcript key as its `history_key`.
 */
export function isClosedSessionOpenIn(slots: readonly ClosableSlot[]): IsClosedSessionOpen {
  return ref => slots.some(s => s.key === ref.key || s.history_key === ref.historyKey)
}

/**
 * Pop the most recently closed session that is not open again. A session the
 * user already reopened another way (History, the palette, a link) is skipped
 * and dropped, so the next press reaches the session closed before it rather
 * than switching to a tab that is already there.
 */
export function takeRecentlyClosedSession(isOpen: IsClosedSessionOpen): ClosedSessionRef | null {
  while (closed.length) {
    const ref = closed.pop()!
    if (!isOpen(ref)) return ref
  }
  return null
}

/**
 * Take one specific entry off the stack, for an Undo that names the close it
 * reverses. `null` when that entry is gone (its close was refused, or ⌘⇧T
 * already reopened it) or when the session is open again, which also drops it.
 */
export function takeClosedSession(ref: ClosedSessionRef, isOpen: IsClosedSessionOpen): ClosedSessionRef | null {
  if (!closed.includes(ref)) return null
  closed = closed.filter(r => r !== ref)
  return isOpen(ref) ? null : ref
}

/**
 * Whether a press would reopen anything, without consuming the entry -- so
 * the caller can skip the leave-guard ask when there is nothing to reopen.
 */
export function hasRecentlyClosedSession(isOpen: IsClosedSessionOpen): boolean {
  return closed.some(r => !isOpen(r))
}

/**
 * Drop the record of a close that did not land (the DELETE was refused and
 * the row comes back), so a refused close is not offered for reopening. Only
 * that close's own entry goes: a later close of the same session may have
 * replaced it on the stack, and a late refusal must not remove that one.
 */
export function forgetClosedSessionRef(ref: ClosedSessionRef | null): void {
  if (!ref) return
  closed = closed.filter(r => r !== ref)
}

/** Test seam: forget every recorded close. */
export function resetRecentlyClosedSessions(): void {
  closed = []
}
registerModuleStateReset(resetRecentlyClosedSessions)
