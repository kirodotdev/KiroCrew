import { useSyncExternalStore } from 'react'
import { loadDrafts, mergeIntoDraft, putFirstInDraft, saveDrafts, setDraft } from './chatDrafts'
import { hasPaneListener, mergePaneDraft } from './chatPaneDrafts'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** Where text goes in a composer that already holds a draft: after it, or in
 *  front of it (a token that only works at the start of a message). */
export type DraftPlace = 'after' | 'first'

/** Join `text` to `draft` at `place`. */
export function joinDraft(place: DraftPlace, draft: string | null | undefined, text: string): string {
  return place === 'first' ? putFirstInDraft(draft, text) : mergeIntoDraft(draft, text)
}

/** A mounted main composer: takes `text` for `slot` and says whether it did. With
 *  `showingOnly`, it takes it only when that slot is the one on screen; otherwise
 *  it takes it only when its draft save succeeds, and puts its in-memory draft
 *  back when the save fails. */
type MainComposer = (slot: string, text: string, showingOnly: boolean, place: DraftPlace) => boolean

const mainComposers = new Set<MainComposer>()

/** Register a main chat composer as a destination for restored text. */
export function registerMainComposer(target: MainComposer): () => void {
  mainComposers.add(target)
  return () => { mainComposers.delete(target) }
}

/** Whether a main chat composer is mounted, and so owns the stored drafts. */
export function hasMainComposer(): boolean { return mainComposers.size > 0 }

/** Text no composer showed and no stored draft took, per chat, until a composer
 *  showing that chat takes it with `takeHeldText`. In memory only: the last
 *  resort when the browser will not store the draft. */
const held = new Map<string, string>()
const heldListeners = new Set<() => void>()
const notifyHeld = () => { for (const listener of heldListeners) listener() }
const subscribeHeld = (listener: () => void) => { heldListeners.add(listener); return () => { heldListeners.delete(listener) } }

/** Take `slot`'s held text, once: a second caller gets `undefined`. */
export function takeHeldText(slot: string): string | undefined {
  const text = held.get(slot)
  if (text === undefined) return undefined
  held.delete(slot)
  notifyHeld()
  return text
}

/** `slot`'s held text, re-read whenever held text changes. */
export function useHeldText(slot: string | null | undefined): string | undefined {
  return useSyncExternalStore(subscribeHeld, () => (slot ? held.get(slot) : undefined))
}

export function __heldTextForTests(): Record<string, string> { return Object.fromEntries(held) }
export function __resetHeldTextForTests(): void { held.clear() }
registerModuleStateReset(__resetHeldTextForTests)

/** Hold `text` for `slot` until a composer showing it takes it (after any text held before). */
export function holdForComposer(slot: string, text: string): void {
  if (!text.trim()) return
  held.set(slot, mergeIntoDraft(held.get(slot), text))
  notifyHeld()
}

/**
 * Where restored text landed: `shown` (a composer on screen for `slot` holds it),
 * `kept` (the stored drafts hold it for `slot`), or `lost` (blank text, or the
 * browser refused to store the draft; nothing kept it, so the caller falls back
 * to its own recovery).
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
  // A mounted composer owns the stored drafts and would overwrite a write made
  // here with its own copy on its next save, so only an unmounted page writes them.
  if (mainComposers.size > 0) return 'lost'
  const drafts = loadDrafts()
  setDraft(drafts, slot, joinDraft(place, drafts[slot], text))
  return saveDrafts(drafts) ? 'kept' : 'lost'
}

/** Put `text` into `slot`'s composer, holding it for that chat when nothing
 *  shows or stores it, and report whether that composer is visible. */
export function restoreToComposer(slot: string, text: string): boolean {
  const landed = keepInComposer(slot, text)
  if (landed === 'lost') holdForComposer(slot, text)
  return landed === 'shown'
}
