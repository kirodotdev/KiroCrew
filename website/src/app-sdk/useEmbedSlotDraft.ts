/**
 * The embed's unsent draft, parked per slot in the same stores the full chat
 * uses (`chatDrafts` for the text, `chatPasteDrafts` for the blocks behind its
 * `[ Paste #N · M lines ]` chips). An app that swaps `ChatEmbed` for
 * `ChatPanel` on one slot, or re-mounts the embed, then finds the same draft
 * and live chips the other surface left, instead of a chip label with no block.
 *
 * Every change is written in the effect that follows its render, with no
 * debounce: the full chat reads the stores while it renders, which in a swap
 * is before this embed's unmount cleanup, so a write held for later would
 * reach storage after the receiving chat had already read an older draft.
 * Each write reads the store fresh and changes only this slot, so the embed
 * never holds a stale copy of other slots' drafts to write back. A cleared
 * draft (a send) removes the slot from both stores, as the full chat's
 * clear-on-send does.
 */
import { useEffect, useRef } from 'react'

import { loadDrafts, saveDrafts, setDraft as setSlotDraft } from '../utils/chatDrafts'
import { loadPasteDrafts, savePasteDrafts, setPasteDraft } from '../utils/chatPasteDrafts'
import type { PasteBlock } from '../utils/pasteTokens'

export interface EmbedSlotDraft {
  text: string
  pastes: PasteBlock[]
}

/** What the full chat (or an earlier embed) left for `slot`. */
export function loadEmbedSlotDraft(slot: string): EmbedSlotDraft {
  return { text: loadDrafts()[slot] ?? '', pastes: loadPasteDrafts()[slot] ?? [] }
}

const sameDraft = (a: EmbedSlotDraft, b: EmbedSlotDraft) =>
  a.text === b.text && JSON.stringify(a.pastes) === JSON.stringify(b.pastes)

/**
 * Keep `slotKey`'s stored draft in step with the composer. On mount it reads
 * the slot's stored draft again and hands it to `restore` when it differs from
 * what the composer shows: a surface leaving the slot in the same commit saves
 * on unmount, after this embed's first render read it. A `slotKey` change
 * does the same when the new slot holds a draft.
 */
export function useEmbedSlotDraft(
  slotKey: string,
  text: string,
  pastes: PasteBlock[],
  restore: (draft: EmbedSlotDraft) => void,
): void {
  const shownRef = useRef<string | null>(null)
  /** What this slot's stores hold from the embed; `null` after a slot switch,
   *  when they hold neither half, so the next edit writes both. */
  const writtenRef = useRef<EmbedSlotDraft | null>({ text, pastes })

  useEffect(() => {
    const written = writtenRef.current
    writtenRef.current = { text, pastes }
    if (shownRef.current === null) {
      shownRef.current = slotKey
      const stored = loadEmbedSlotDraft(slotKey)
      if (!sameDraft(stored, { text, pastes })) restore(stored)
      return
    }
    if (shownRef.current !== slotKey) {
      // A slot that holds a draft shows it, so the embed never writes over it.
      // An empty slot takes the embed's draft as it is: the previous slot keeps
      // what it held, and the next edit is the new slot's.
      shownRef.current = slotKey
      writtenRef.current = null
      const stored = loadEmbedSlotDraft(slotKey)
      if ((stored.text || stored.pastes.length) && !sameDraft(stored, { text, pastes })) restore(stored)
      return
    }
    // Both halves are written together so they share one retention clock: a
    // text-only edit must not leave the chip's block to expire before its token.
    if (written?.text !== text || written?.pastes !== pastes) {
      const drafts = loadDrafts()
      setSlotDraft(drafts, slotKey, text)
      saveDrafts(drafts)
      const pasteDrafts = loadPasteDrafts()
      setPasteDraft(pasteDrafts, slotKey, pastes)
      savePasteDrafts(pasteDrafts)
    }
  }, [slotKey, text, pastes, restore])
}
