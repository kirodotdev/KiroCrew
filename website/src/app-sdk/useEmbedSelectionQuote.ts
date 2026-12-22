/**
 * The ChatEmbed's selection Quote, the dashboard chat's own
 * (`chat-core/composer/selectionActions.ts`): text selected in a reply lands
 * in the embed's draft as `>` lines below what is typed, with the transit
 * flight. There is no Ask: the Side Chat it opens is the dashboard's, and an
 * embed has none.
 *
 * A quote is the person's own edit, so it sets `draftFromUserRef` (undo
 * records it) and calls `noteDraftEdit` (it holds the draft). The setter takes
 * an updater, so two quotes in one tick both land.
 *
 * The composer may not have focus when a quote is made, so the slot's saved
 * draft is taken in first (`syncDraft`), as a focus does before typing: a quote
 * added to a stale draft would be saved over a newer one from another tab.
 */
import { useCallback, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import { flushSync } from 'react-dom'
import { useSelectionQuoteAsk, type SelectionQuoteAsk } from '../chat-core/composer/selectionActions'
import { isTouchDevice } from '../utils/isTouchDevice'

export interface EmbedSelectionQuoteOptions {
  slotKey: string
  setDraft: Dispatch<SetStateAction<string>>
  /** Takes a newer saved draft into the composer (`useEmbedSlotDraft`). */
  syncDraft: () => void
  /** Gives the next draft change an undo step of its own (`useUndoHistory`). */
  endUndoBurst: () => void
  /** The embed's "this draft change is the person's" flag, read by its undo history. */
  draftFromUserRef: MutableRefObject<boolean>
  /** Marks the draft as edited by the person (`useEmbedDraftPresence`). */
  noteDraftEdit: () => void
  textareaRef: MutableRefObject<HTMLTextAreaElement | null>
}

export function useEmbedSelectionQuote({ slotKey, setDraft, syncDraft, endUndoBurst, draftFromUserRef, noteDraftEdit, textareaRef }: EmbedSelectionQuoteOptions): Pick<SelectionQuoteAsk, 'onQuote' | 'quoteFlight' | 'endQuoteFlight'> {
  const setInput = useCallback((next: SetStateAction<string>) => {
    // The sync and the quote each commit on their own, with the undo burst ended
    // after each, so one undo takes back the quote alone, however short: never
    // the synced draft with it, nor the quote with the next keystroke.
    flushSync(syncDraft)
    endUndoBurst()
    draftFromUserRef.current = true
    noteDraftEdit()
    flushSync(() => setDraft(next))
    endUndoBurst()
  }, [setDraft, syncDraft, endUndoBurst, draftFromUserRef, noteDraftEdit])
  // On the next frame, once the quoted draft is on screen, so the focus's
  // draft sync reads it. A touch device scrolls the box into view instead of
  // focusing it, which would raise the keyboard over the reply.
  const revealComposer = useCallback(() => {
    requestAnimationFrame(() => {
      const el = textareaRef.current
      if (!el) return
      if (!isTouchDevice()) el.focus()
      else if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' })
    })
  }, [textareaRef])
  const { onQuote, quoteFlight, endQuoteFlight } = useSelectionQuoteAsk({ slot: slotKey, setInput, revealComposer })
  return { onQuote, quoteFlight, endQuoteFlight }
}
