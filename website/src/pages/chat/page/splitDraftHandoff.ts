import { useCallback, useEffect, useLayoutEffect, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'

import type { ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import { hasPaneListener, mergePaneDraft, readPaneDraft, takePaneDraft, writePaneDraft } from '../../../utils/chatPaneDrafts'
import { loadDrafts, mergeIntoDraft, putFirstInDraft, setDraft } from '../../../utils/chatDrafts'
import { setFileDraft } from '../../../utils/chatFileDrafts'
import { pasteDraftsSaveFailed, setPasteDraft } from '../../../utils/chatPasteDrafts'
import type { PasteBlock } from '../../../utils/pasteTokens'
import { holdSplitDraftHandoff, pendSplitDraftHandoff, readPendingSplitDraftHandoffs, readSplitDraftHandoff, recordSplitDraftHandoff, takePendingSplitDraftHandoffs, watchPaneParks } from '../../../utils/splitDraftHandoffRecord'
import type { ComposerDraftStores } from './composerDrafts'

/**
 * Split View's draft hand-off. A Split View pane keeps its composer in its own
 * per-slot store (`chatPaneDrafts`), apart from this page's, so without this
 * the chat opened into split view showed an empty composer while its unsent
 * draft sat in the hidden page composer.
 *
 * Entering split view copies the page's draft of its chat (text, staged files,
 * collapsed pastes) into the pane store, where the pane showing that chat takes
 * it. The page keeps its own copy, in localStorage, as the fallback that
 * outlives a closed tab, and takes the pane's draft on pagehide; the moved chat
 * is recorded in sessionStorage. Leaving split view, or the next mount of this
 * page after a reload or a navigation away in split view, REPLACES the page's
 * copy with the pane's draft (empty when the pane sent it), joined by any text
 * that reached the page's copy while split view was open, and retires the
 * pane's copy and the record. If the hand-off cannot be recorded, nothing moves.
 * Staged session references stay with the page: a pane cannot stage them.
 */
interface SplitDraftHandoffOptions {
  splitOn: boolean
  /** False for a popout or an embedded page: it shares the tab's sessionStorage, not its split view. */
  ownsSplit: boolean
  composerSlotRef: MutableRefObject<string | null>
  composerDraft: ComposerDraftStore
  stores: ComposerDraftStores
  /** Render-current staging: the effect-synced refs lag a restore of the same mount. */
  stagedNowRef: MutableRefObject<{ files: string[]; pastes: PasteBlock[] }>
  setPendingFiles: Dispatch<SetStateAction<string[]>>
  setPasteBlocks: (blocks: PasteBlock[]) => void
}

export function useSplitDraftHandoff({
  splitOn, ownsSplit, composerSlotRef, composerDraft, stores, stagedNowRef, setPendingFiles, setPasteBlocks,
}: SplitDraftHandoffOptions) {
  const { drafts, fileDrafts, pasteDrafts, saveDrafts } = stores
  const enteredRef = useRef(false)
  // The page's text when it was copied into the pane, in this mount only.
  const entryRef = useRef<string | null>(null)
  // True until this mount's effects have run (reset by the last one).
  const mountRef = useRef(true)
  // In render, before a pane's layout effect reads its copy: a pending hand-back a later save outdated is dropped.
  const prunedRef = useRef(false)
  if (!prunedRef.current) {
    prunedRef.current = true
    for (const [slot, base] of readPendingSplitDraftHandoffs()) {
      if ((drafts.current[slot] ?? '') !== base) { takePendingSplitDraftHandoffs(slot); takePaneDraft(slot) }
    }
  }
  // Put `slot`'s pane draft in place of the page's stored one, and save it.
  const storePaneDraft = useCallback((slot: string) => {
    const live = composerSlotRef.current === slot
    // What reached the page's copy while split (a palette insert, a restored question) joins the pane's draft, in the pane copy too: a reload hands that back.
    const now = live ? composerDraft.get() : (drafts.current[slot] ?? '')
    let parked = readPaneDraft(slot)
    if (entryRef.current !== null && now !== entryRef.current) {
      parked = { ...parked, text: withArrivals(parked.text, entryRef.current, now) }
      writePaneDraft(slot, parked)
    }
    setDraft(drafts.current, slot, parked.text)
    setFileDraft(fileDrafts.current, slot, parked.files)
    setPasteDraft(pasteDrafts.current, slot, parked.pastes)
    // saveDrafts leaves the paste blocks out of its result: a refused one keeps the pane copy too.
    const saved = saveDrafts() && !pasteDraftsSaveFailed()
    // The stored copy now holds the pane's text: arrivals are counted from it.
    if (entryRef.current !== null && !live) entryRef.current = parked.text
    return { parked, saved }
  }, [drafts, fileDrafts, pasteDrafts, saveDrafts, composerSlotRef, composerDraft])
  // The live composer takes it too when it shows `slot`. Once saved the page owns
  // the draft; a refused save keeps the pane copy pending for the next mount.
  const handBack = useCallback((slot: string) => {
    const { parked, saved } = storePaneDraft(slot)
    entryRef.current = null
    if (composerSlotRef.current === slot) {
      composerDraft.set(parked.text)
      setPendingFiles(parked.files)
      setPasteBlocks(parked.pastes)
    }
    // Unpendable too: the record and the pane copy stay for the next mount.
    if (!saved && !pendSplitDraftHandoff(slot, loadDrafts()[slot] ?? '')) return
    holdSplitDraftHandoff(null)
    if (saved) takePaneDraft(slot)
  }, [storePaneDraft, composerSlotRef, composerDraft, setPendingFiles, setPasteBlocks])
  // Leaving the page in split view: its unmount save wrote the hidden composer's
  // text, so the stored copy takes the pane's draft (parked in a layout cleanup).
  const splitOwnedRef = useRef(false)
  splitOwnedRef.current = splitOn && ownsSplit
  useEffect(() => () => {
    const slot = readSplitDraftHandoff()
    if (splitOwnedRef.current && slot) storePaneDraft(slot)
  }, [storePaneDraft])
  // A closed tab loses the pane's sessionStorage copy, so the page's stored copy
  // takes the pane's edits or send: once a live pane has parked (its listener may
  // run after this one), or at once when no pane shows the chat.
  useEffect(() => {
    if (!splitOn || !ownsSplit) return
    const flush = () => { const slot = readSplitDraftHandoff(); if (slot && !hasPaneListener(slot)) storePaneDraft(slot) }
    const unwatch = watchPaneParks((slot) => { if (slot === readSplitDraftHandoff()) storePaneDraft(slot) })
    window.addEventListener('pagehide', flush)
    return () => { unwatch(); window.removeEventListener('pagehide', flush) }
  }, [splitOn, ownsSplit, storePaneDraft])
  // A layout effect: the pane showing the chat subscribed in its own layout
  // effect of this commit, so it takes the draft before the first paint.
  useLayoutEffect(() => {
    if (!splitOn || !ownsSplit || enteredRef.current) return
    enteredRef.current = true
    const slot = composerSlotRef.current
    const text = composerDraft.get()
    const [pending] = slot ? takePendingSplitDraftHandoffs(slot) : []
    const recorded = readSplitDraftHandoff()
    if (slot && pending && mountRef.current && (drafts.current[slot] ?? '') === pending[1]) {
      // A mount's page holds the older text: the pane copy is the hand-off again, or stays pending.
      if (!recorded && recordSplitDraftHandoff(slot)) { entryRef.current = text; return }
      pendSplitDraftHandoff(slot, pending[1])
    } else if (slot && pending) takePaneDraft(slot) // The refused hand-back is in this page's composer now.
    const { files, pastes } = stagedNowRef.current
    // A reload's record is kept, and arrivals count from what the page holds of it now.
    if (recorded) { entryRef.current = recorded === slot ? text : (drafts.current[recorded] ?? ''); return }
    if (!slot || (!text && !files.length && !pastes.length)) return
    // Recorded first: unrecorded, nothing moves.
    if (!recordSplitDraftHandoff(slot)) return
    entryRef.current = text
    // A pane copy in memory only: a reload must not replace the page's with nothing.
    if (!mergePaneDraft(slot, text, files, pastes)) holdSplitDraftHandoff(slot)
  }, [splitOn, ownsSplit, composerSlotRef, composerDraft, stagedNowRef, drafts])
  // Passive: it runs after the panes parked their composers on unmount, and
  // after this page's slot restore and composer-key advance of the same commit.
  useEffect(() => {
    if (splitOn || !ownsSplit) return
    // A mount (enteredRef false) still owes the hand-back of a split this tab
    // left by reloading or navigating away.
    enteredRef.current = false
    // A mount takes a pending hand-back unless a later save stored newer text.
    for (const [pending, base] of mountRef.current ? takePendingSplitDraftHandoffs() : []) {
      if ((drafts.current[pending] ?? '') === base) handBack(pending)
      else takePaneDraft(pending)
    }
    const slot = readSplitDraftHandoff()
    if (slot) handBack(slot)
  }, [splitOn, ownsSplit, handBack, drafts])
  useEffect(() => { mountRef.current = false }, [])
}

/** `pane` joined by what was added to the page's copy, `entry` then `now`: in front when it went in front. */
function withArrivals(pane: string, entry: string, now: string): string {
  if (now.startsWith(entry)) return mergeIntoDraft(pane, now.slice(entry.length).trim())
  if (now.endsWith(entry)) return putFirstInDraft(pane, now.slice(0, now.length - entry.length).trim())
  return mergeIntoDraft(pane, now)
}
