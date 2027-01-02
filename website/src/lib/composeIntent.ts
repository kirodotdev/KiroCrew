import { registerModuleStateReset } from './moduleStateReset'

/** Compose intent: the user focused or typed in a chat's composer.
 *
 *  A chat whose session the idle sweep reclaimed while its window kept focus
 *  gets no new focus, tab or window event, so its first send would wait out
 *  the whole `session/load`. The websocket hook binds a sender here
 *  (`attachFocusRelay` in hooks/websocket/attention.ts) that re-announces the
 *  slot so the server re-arms its resume prefetch; that sender owns the
 *  throttle and the gating. Before it binds (or after it unbinds) this is a
 *  no-op: compose intent is a best-effort optimization, never load-bearing. */
type ComposeIntentSender = (slot: string, typing: boolean) => void
let sender: ComposeIntentSender = () => {}

export function bindComposeIntentSender(fn: ComposeIntentSender | null): void {
  sender = fn ?? (() => {})
}

/** *typing* says a key was pressed that makes text: a message is coming, so the server
 *  starts the session at once instead of after the wait that absorbs tab flipping. The
 *  caret arriving in the box alone does not say that much. */
export function emitComposeIntent(slot: string | null | undefined, typing = false): void {
  if (slot) sender(slot, typing)
}

/** Whether the press *e* makes text, or belongs to an input method that will ('Process'; a
 *  phone's keyboard names every key 'Unidentified'). A press with
 *  Ctrl, Cmd or Alt held is a shortcut (copy, search, the next chat), which a person uses in
 *  a chat they only read. A character that needs one of them (AltGr, Option) counts as one
 *  too: the plain key after it says that a message is coming. */
export const makesText = (e: Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'altKey'>): boolean =>
  !e.ctrlKey && !e.metaKey && !e.altKey && (e.key.length === 1 || e.key === 'Process' || e.key === 'Unidentified')
registerModuleStateReset(() => bindComposeIntentSender(null))
