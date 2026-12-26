import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Whether each chat's composer holds text right now, as a boolean per chat and never
 * the text. The saved draft (`chatDrafts`) trails typing by `DRAFT_SAVE_DEBOUNCE_MS`,
 * so a reader that must know about typing as it happens (the Thinking-row tip) asks
 * here first. A chat the composer has not reported yet is unknown, not empty.
 */
const presence = new Map<string, boolean>()

/** Called with every committed composer text; keeps only whether it is non-blank. */
export function noteComposerDraftPresence(slot: string, text: string): void {
  presence.set(slot, text.trim() !== '')
}

/** True or false once the composer has reported for `slot`, else `undefined`. */
export function composerDraftPresence(slot: string): boolean | undefined {
  return presence.get(slot)
}

registerModuleStateReset(() => presence.clear())
