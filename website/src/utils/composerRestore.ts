import { loadDrafts, mergeIntoDraft, putFirstInDraft, saveDrafts, setDraft } from './chatDrafts'
import { hasPaneListener, mergePaneDraft } from './chatPaneDrafts'

/** Where text goes in a composer that already holds a draft: after it, or in
 *  front of it (a token that only works at the start of a message). */
export type DraftPlace = 'after' | 'first'

/** Join `text` to `draft` at `place`. */
export function joinDraft(place: DraftPlace, draft: string | null | undefined, text: string): string {
  return place === 'first' ? putFirstInDraft(draft, text) : mergeIntoDraft(draft, text)
}

/** A mounted main composer: takes `text` for `slot` and says whether it did.
 *  With `showingOnly`, it takes it only when that slot is the one on screen. */
type MainComposer = (slot: string, text: string, showingOnly: boolean, place: DraftPlace) => boolean

const mainComposers = new Set<MainComposer>()

/** Register a main chat composer as a destination for restored text. */
export function registerMainComposer(target: MainComposer): () => void {
  mainComposers.add(target)
  return () => { mainComposers.delete(target) }
}

/**
 * Where restored text landed: `shown` (a composer on screen for `slot` holds it),
 * `kept` (a mounted composer showing another slot, or the stored drafts, hold it
 * for `slot`), or `lost` (blank text, or the browser refused to store the draft).
 */
export type ComposerRestoreResult = 'shown' | 'kept' | 'lost'

/** Put `text` into `slot`'s composer at `place` and say where it landed. */
export function keepInComposer(slot: string, text: string, place: DraftPlace = 'after'): ComposerRestoreResult {
  if (!text.trim()) return 'lost'
  for (const target of mainComposers) if (target(slot, text, true, place)) return 'shown'
  // A pane appends what arrives to its live text, so text that must come first
  // skips it and is kept in the chat's stored draft.
  if (place === 'after' && hasPaneListener(slot)) { mergePaneDraft(slot, text, []); return 'shown' }
  for (const target of mainComposers) if (target(slot, text, false, place)) return 'kept'
  const drafts = loadDrafts()
  setDraft(drafts, slot, joinDraft(place, drafts[slot], text))
  return saveDrafts(drafts) ? 'kept' : 'lost'
}

/** Put `text` into `slot`'s composer and report whether that composer is visible. */
export function restoreToComposer(slot: string, text: string): boolean {
  return keepInComposer(slot, text) === 'shown'
}
