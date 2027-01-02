/**
 * Size-check refusals waiting for their chat to come on screen.
 *
 * A file picked before the upload limits load is checked when they arrive. By
 * then the pane that picked it can be gone: a memory-mode switch in Split View
 * gives the pane's place to the replacement chat, so a new pane mounts for it.
 * The refusal and its "Upload anyway" are held here for the chat the files now
 * belong to, and the first pane that shows that chat takes them. Module scope,
 * so a refusal decided after its pane unmounted is still there when one
 * remounts. The same shape as `slotUploadFailures`, for hints. The chat page
 * keeps its own hints per chat and does not unmount on a memory-mode switch,
 * so it holds nothing here.
 *
 * An entry leaves when a hint takes it (`takeSlotUploadHint`) or its chat is
 * closed (`forgetSlotUploadHint`), and the table keeps only the newest
 * `MAX_HELD`, so a long-lived tab cannot grow it without bound. An entry holds
 * the picked files, so it must not outlive its chat.
 */

import { registerModuleStateReset } from '../lib/moduleStateReset'
import type { UploadAnywayOffer } from '../components/UploadAnyway'

/** Chats with a refusal waiting at once; the oldest is dropped past this. */
export const MAX_HELD = 50

export interface HeldUploadHint {
  message: string
  /** The "Upload anyway" the hint offers, or null when it offers none. */
  offer: UploadAnywayOffer | null
}

// A `Map` iterates in insertion order, so the first key is the oldest entry.
const waiting = new Map<string, HeldUploadHint>()

/** Called with the chat a refusal was just held for. */
type HeldListener = (slot: string) => void
const listeners = new Set<HeldListener>()

/** Hold `hint` for `slot`; a later refusal for the same chat replaces it.
 *  A mounted page or pane showing `slot` hears of it at once
 *  (`onSlotUploadHintHeld`). */
export function holdSlotUploadHint(slot: string, hint: HeldUploadHint): void {
  waiting.delete(slot)
  waiting.set(slot, hint)
  while (waiting.size > MAX_HELD) waiting.delete(waiting.keys().next().value as string)
  for (const listener of [...listeners]) listener(slot)
}

/** Hear of each refusal held from now on; returns the unsubscribe. */
export function onSlotUploadHintHeld(listener: HeldListener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** The refusal held for `slot`, removed so it is shown once. */
export function takeSlotUploadHint(slot: string | null | undefined): HeldUploadHint | undefined {
  if (!slot) return undefined
  const hint = waiting.get(slot)
  waiting.delete(slot)
  return hint
}

/** Drop what is held for a chat that is gone. */
export function forgetSlotUploadHint(slot: string): void {
  waiting.delete(slot)
}

export function clearSlotUploadHints(): void {
  waiting.clear()
  listeners.clear()
}
registerModuleStateReset(clearSlotUploadHints)
