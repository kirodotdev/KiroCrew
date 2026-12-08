/**
 * The embed's unsent draft and paste blocks, kept per slot in the full chat's
 * stores (`chatDrafts`, `chatPasteDrafts`), so `ChatPanel` and a remounted
 * embed show the same draft. A write re-reads the store and changes only this
 * slot's entry, and writes text and blocks together.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

import { DRAFT_SAVE_DEBOUNCE_MS, draftStamp, loadDrafts, saveDrafts, setDraft as putDraft, typedDuringCreate } from '../utils/chatDrafts'
import { loadPasteDrafts, pasteDraftStamp, sanitizePasteBlocks, savePasteDrafts, setPasteDraft } from '../utils/chatPasteDrafts'
import { carryPastes, mergeCarriedDraft, type PasteBlock } from '../utils/pasteTokens'

export interface SlotDraft {
  text: string
  blocks: PasteBlock[]
}

/** What the stores hold for `slot`: an empty draft when they hold nothing. */
export function readSlotDraft(slot: string): SlotDraft {
  return { text: loadDrafts()[slot] ?? '', blocks: loadPasteDrafts()[slot] ?? [] }
}

/** Store `draft` as `slot`'s. An empty text or block list removes that entry. */
export function writeSlotDraft(slot: string, draft: SlotDraft): void {
  const drafts = loadDrafts()
  putDraft(drafts, slot, draft.text)
  saveDrafts(drafts)
  const pastes = loadPasteDrafts()
  setPasteDraft(pastes, slot, draft.blocks)
  savePasteDrafts(pastes)
}

/** A composer left at `base` takes the stored draft; text another writer appended to `base`
 *  is appended to the composer's, chips renumbered; any other change keeps the composer's. */
export function mergeSlotDrafts(base: SlotDraft, stored: SlotDraft, local: SlotDraft): SlotDraft {
  if (draftKey(local) === draftKey(base)) return stored
  const appended = appendedTo(base.text, stored.text)
  if (appended === null) return local
  const baseIds = new Set(base.blocks.map(b => b.id))
  const carried = carryPastes(appended, stored.blocks.filter(b => !baseIds.has(b.id)), local.blocks)
  return { text: base.text ? local.text + carried.text : mergeCarriedDraft(local.text, carried), blocks: carried.pastes }
}

const TRAILING_NEWLINE_RUN = /(?:\r?\n[^\S\n]*)+$/
const appendedTo = (base: string, stored: string): string | null => {
  const exact = typedDuringCreate(base, stored)
  if (exact !== null) return exact
  const trimmed = base.replace(TRAILING_NEWLINE_RUN, '')
  return trimmed === base ? null : typedDuringCreate(trimmed, stored)
}

const draftKey = (d: SlotDraft) => JSON.stringify([d.text, sanitizePasteBlocks(d.blocks) ?? []])
const stampOf = (slot: string) => Math.max(draftStamp(slot) ?? 0, pasteDraftStamp(slot) ?? 0)
// Empty drafts have no store stamp. The preceding millisecond fences out older
// writes while leaving this read's millisecond open to a concurrent writer.
const beforeRead = () => Date.now() - 1
const readBarrierOf = (slot: string) => Math.max(stampOf(slot), beforeRead())

interface EmbedSlotDraftOptions {
  slotKey: string
  text: string
  blocks: PasteBlock[]
  /** What the composer was seeded with on mount (`readSlotDraft(slotKey)`). */
  seed: SlotDraft
  /** Put another slot's stored draft into the composer. */
  restore: (draft: SlotDraft) => void
}

/**
 * Save the draft under the slot it belongs to as it changes, and swap in the
 * stored draft on a re-prop, as the full chat does on a slot switch.
 *
 * Typing waits out the full chat's debounce; a blocks change (a paste, a chip
 * delete, a send's new empty list) is saved at once. Anything pending is saved
 * on a blur, a re-prop, an unmount or an unload. The blur covers an app's swap:
 * the click blurs the editor first, and `ChatPanel` reads the stores while it
 * renders, before the embed's unmount runs.
 *
 * Another writer can change the slot's entry while the embed is mounted (a
 * question card's answers handed back, the full chat edited while this page
 * was hidden). A save first merges such an entry into the composer's draft
 * against the last draft this embed stored or took in, and `sync` (on focus,
 * and when the page is shown) takes it in before the person types. A stale
 * copy (the full chat saves its whole map, read when it mounted) does not move
 * the slot's touch stamp, so it is written over; an emptied entry (a send from
 * the full chat) leaves the composer as it is.
 */
export function useEmbedSlotDraft({ slotKey, text, blocks, seed, restore }: EmbedSlotDraftOptions): { flush: () => void; sync: () => void } {
  const owner = useRef(slotKey)
  // What the composer showed when this hook last looked.
  const shown = useRef<SlotDraft>(seed)
  // The owner's stored draft as this embed last wrote or took it in, and its stamp then.
  const base = useRef<SlotDraft>(seed)
  const [seedStamp] = useState(() => readBarrierOf(slotKey))
  const baseStamp = useRef(seedStamp)
  const pending = useRef<SlotDraft | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const restoreRef = useRef(restore)
  restoreRef.current = restore

  const show = useCallback((d: SlotDraft) => {
    shown.current = d
    restoreRef.current(d)
  }, [])

  const settle = useCallback((local: SlotDraft, adopt: boolean, edited: boolean) => {
    const slot = owner.current
    const stored = readSlotDraft(slot)
    const stamp = stampOf(slot)
    let draft = local
    if (draftKey(stored) !== draftKey(base.current)) {
      if (stored.text || stored.blocks.length) {
        if (stamp > baseStamp.current) draft = mergeSlotDrafts(base.current, stored, local)
      } else if (!edited) {
        base.current = stored
        baseStamp.current = Math.max(baseStamp.current, stamp, beforeRead())
        return
      }
    } else if (!edited) return
    if (adopt && draft !== local) show(draft)
    const wrote = draftKey(draft) !== draftKey(stored)
    if (wrote) writeSlotDraft(slot, draft)
    base.current = draft
    const writtenAt = stampOf(slot)
    baseStamp.current = Math.max(baseStamp.current, stamp, writtenAt, beforeRead())
  }, [show])

  /** Save what is pending; with `adopt`, a merge is also shown in the composer. */
  const write = useCallback((adopt: boolean) => {
    if (timer.current) { clearTimeout(timer.current); timer.current = null }
    const next = pending.current
    pending.current = null
    if (next) settle(next, adopt, true)
  }, [settle])

  const flush = useCallback(() => write(true), [write])
  const flushQuiet = useCallback(() => write(false), [write])

  const sync = useCallback(() => {
    if (pending.current) write(true)
    else settle(shown.current, true, false)
  }, [write, settle])

  useEffect(() => {
    if (owner.current !== slotKey) {
      // Anything still pending is the outgoing slot's.
      write(false)
      owner.current = slotKey
      const stored = readSlotDraft(slotKey)
      base.current = stored
      baseStamp.current = readBarrierOf(slotKey)
      show(stored)
      return
    }
    const blocksChanged = blocks !== shown.current.blocks
    if (!blocksChanged && text === shown.current.text) return
    shown.current = { text, blocks }
    pending.current = { text, blocks }
    if (blocksChanged) { write(true); return }
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(flush, DRAFT_SAVE_DEBOUNCE_MS)
  }, [slotKey, text, blocks, write, flush, show])

  useEffect(() => {
    window.addEventListener('beforeunload', flush)
    return () => {
      window.removeEventListener('beforeunload', flush)
      flushQuiet()
    }
  }, [flush, flushQuiet])

  return { flush, sync }
}
