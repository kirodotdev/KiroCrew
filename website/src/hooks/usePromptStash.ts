/**
 * Wires the prompt stash (`utils/promptStash.ts`) to one composer.
 *
 * The host passes its controlled draft (text + paste blocks) and setters; the
 * hook returns a keydown handler to attach to the element that wraps the
 * composer, `stash` / `restoreLatest` actions for menu items, the current
 * stack size for the status label, a short visible notice, and a live-region
 * message describing the last stash action for screen readers.
 *
 * The handler claims Cmd/Ctrl+S ONLY for keystrokes inside the composer, and
 * only when it acts (stash, restore, refusal at the cap or over attachments):
 * then it calls `preventDefault` (no browser "save page" dialog) and
 * `stopPropagation` (document-level Cmd/Ctrl+S handlers, such as an artifact
 * editor's save, do not also fire). A no-op press reaches document-level
 * handlers unprevented, and only its browser default is cancelled afterwards,
 * at `window`. Outside the composer the chord is untouched. With no slot, or
 * while the composer is disabled/read-only, the chord is not claimed.
 *
 * Staged files and images travel with the draft when the host can put files
 * back (`onFilesChange`): the entry keeps their paths, and a restore first
 * asks the gateway about them in one stat-only request and leaves out, and
 * names, a file it reports missing. Every other attachment (a session
 * reference, a quote, an upload in flight, a knowledge chip, or files on a
 * host that cannot put them back) refuses both actions and leaves the draft
 * and the stack untouched.
 *
 * With two or more drafts visible, the chord in an empty composer opens a list
 * of them (`pickerEntries`, newest first) instead of restoring the latest; the
 * list restores or discards the chosen entry through the same bodies the menu
 * rows use for the latest.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type React from 'react'
import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { apiTransport } from '../api/apiTransport'
import { withDeadline } from '../lib/withDeadline'
import type { PasteBlock } from '../utils/pasteTokens'
import { displayBasename } from '../utils/pathBasename'
import type { PromptStashEntry } from '../utils/promptStash'
import {
  addStashEntry,
  PROMPT_STASH_CHANGED_EVENT,
  PROMPT_STASH_MAX,
  PROMPT_STASH_MAX_BYTES,
  isDraftEmpty,
  isStashChord,
  loadPromptStash,
  makeStashEntry,
  otherSlotsStashKeys,
  planStashChord,
  promptStashBytes,
  promptStashKey,
  removePromptStashKeys,
  removeStashEntry,
  stashEntryFiles,
  stashEntryWriteBytes,
  stashKeysBytes,
  stashWriteFits,
  storedEntryBytes,
  withPromptStashLock,
} from '../utils/promptStash'

/** Paste blocks compared by content: a host that defaults its prop to `[]`
 *  hands a fresh array on every render, so identity alone would treat any
 *  re-render (such as the + menu closing) as a changed draft. */
function sameBlocks(a: PasteBlock[], b: PasteBlock[]): boolean {
  return a === b || (a.length === b.length && JSON.stringify(a) === JSON.stringify(b))
}

function sameFiles(a: readonly string[], b: readonly string[]): boolean {
  return a === b || (a.length === b.length && a.every((f, i) => f === b[i]))
}

const NO_FILES: string[] = []

/** The composer as one stash action saw it. */
interface StashDraft { value: string, blocks: PasteBlock[], files: string[] }

function sameDraft(a: StashDraft, b: StashDraft): boolean {
  return a.value === b.value && sameBlocks(a.blocks, b.blocks) && sameFiles(a.files, b.files)
}

/** Longest a restore waits for the gateway's answer about its stashed files. */
const FILE_PROBE_TIMEOUT_MS = 4000

/** The stashed paths the gateway names `missing`, asked in one stat-only
 *  request. `missing` also covers a path the gateway will not read (it never
 *  tells the two apart), so the restore treats that one as gone too. Anything
 *  but a well-formed 200 (another status, a malformed body, a path the reply
 *  leaves out, a network error, the deadline) keeps every file. */
async function stashedFilesGone(paths: string[]): Promise<Set<string>> {
  const gone = new Set<string>()
  try {
    const kinds = await withDeadline(FILE_PROBE_TIMEOUT_MS, undefined, async (signal) => {
      const res = await apiTransport.request('/api/file-kinds', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' },
        body: JSON.stringify({ paths }),
        signal,
      })
      if (res.status !== 200) return null
      const body = (await res.json()) as { kinds?: unknown } | null
      return body && typeof body.kinds === 'object' && body.kinds ? body.kinds as Record<string, unknown> : null
    })
    if (kinds) for (const p of paths) if (kinds[p] === 'missing') gone.add(p)
  } catch { /* every file is kept */ }
  return gone
}

const fileNames = (paths: readonly string[]): string => fmtList(paths.map(p => displayBasename(p) || p))

export interface UsePromptStashOptions {
  /** Chat slot the stack belongs to. Falsy disables the feature. */
  slotKey: string | null | undefined
  value: string
  blocks: PasteBlock[]
  /** Receives the hook's programmatic writes (clear on stash, fill on restore).
   *  A host with its own undo history should treat these as a new base, not
   *  an undoable step. */
  onChange: (value: string) => void
  onBlocksChange?: (blocks: PasteBlock[]) => void
  /** The staged file paths that travel with the draft. Pass them only with
   *  `onFilesChange`; a host that cannot put files back counts its files in
   *  `attachmentCount` instead. */
  files?: string[]
  /** Replaces the staged files: `[]` when a stash clears the composer, the
   *  files kept when a restore puts a draft back. */
  onFilesChange?: (files: string[]) => void
  /** Reseeds host-owned undo history after a programmatic replacement. Called
   *  even when the replacement text is unchanged, because its paste blocks may
   *  still have changed. */
  onReseed?: (value: string, blocks: PasteBlock[]) => void
  /** Disabled or read-only composer: the chord is left alone. */
  inert?: boolean
  /** Pending attachments the stash cannot keep (session refs, a quote, an
   *  upload in flight, a knowledge chip, files without `onFilesChange`). Any
   *  refuses both actions. */
  attachmentCount?: number
  /** Chord label shown in messages, e.g. `⌘S` or `Ctrl+S`. */
  chordLabel: string
  /** Touch / coarse-pointer composer: there is no Cmd/Ctrl to press, so any
   *  message that would tell the user to press the chord points at the menu
   *  instead. The host passes the input method (`isTouchDevice()`), not the
   *  narrow-viewport signal that mounts the overflow: a keyboard user in a
   *  narrow window can still press the chord. */
  touch?: boolean
  /** The glyph of the menu that holds the stash rows on this host (`+` or
   *  `⋯`), named by the touch messages. */
  menuGlyph?: string
}

export type PromptStashDisabledReason = 'full' | 'attachments' | 'empty' | null

/** What a host's send reports: a promise of whether the server confirmed
 *  delivery, or nothing when the host cannot tell. Only `true` consumes a
 *  restored stash entry; `false`, a rejection and no answer all keep it. */
export type PromptStashSendResult = void | Promise<boolean>

export interface PromptStashState {
  count: number
  full: boolean
  /** `stash` would act: non-empty draft, no attachments, stack not full. */
  canStash: boolean
  /** Why the menu's stash row is disabled, when the draft state explains it. */
  stashDisabledReason: PromptStashDisabledReason
  /** `restoreLatest` would act: something stashed, no attachments, empty composer. */
  canRestore: boolean
  /** Text for a polite live region; set on every stash action. */
  announcement: string
  /** Bumped with every `announcement`, including one whose text repeats the
   *  last. Render it as the `key` of the node holding the text so a repeated
   *  refusal replaces the text node and is announced again. */
  announcementKey: number
  /** Set when a stash could not be written to storage; the draft was kept. */
  error: string
  /** Short visible status for the last action (stashed, stash full, nothing
   *  to restore, attachments pending). Cleared by the next edit. */
  notice: string
  /** `ok` for a confirmation, `warn` for a refusal. */
  noticeTone: 'ok' | 'warn'
  /** Move the draft onto the stack and clear the composer. */
  stash: () => void
  /** Put the latest entry into an empty composer. */
  restoreLatest: () => void
  /** `restoreOrList` would act: something stashed and the composer is live. */
  canRestoreOrList: boolean
  /** What the chord does in an empty composer, for the status line's count:
   *  one draft comes back, several open the list. A draft in the composer is
   *  never stashed or replaced; the line says to stash or send it first. */
  restoreOrList: () => void
  /** Run the host's composer send. A restored draft's entry is removed only
   *  when the returned promise resolves `true` (confirmed delivery). */
  trackSend: (send: () => PromptStashSendResult) => void
  /** Entries other sessions hold, offered for clearing after a refusal at the
   *  byte budget. 0 when there is no such offer. */
  reclaimCount: number
  /** Delete exactly the entries counted in `reclaimCount`. The status line
   *  calls it only after the user confirms. */
  clearOtherSessions: () => void
  /** `discardLatest` would act: something stashed and the composer is live. */
  canDiscard: boolean
  /** Delete the entry `restoreLatest` would bring back, without touching the
   *  composer. The status line then offers `undoDiscard`. */
  discardLatest: () => void
  /** A discard can still be undone: set by `discardLatest`, cleared by the
   *  next edit, slot change or undo. */
  canUndoDiscard: boolean
  /** Put the last discarded entry back with its original id and time, so it
   *  returns to the same place in the stack. */
  undoDiscard: () => void
  /** The drafts the chord's list offers, newest first, or `null` while the
   *  list is closed. It follows storage while open and closes when emptied. */
  pickerEntries: PromptStashEntry[] | null
  /** Restore this entry, as `restoreLatest` does for the latest, and close the list. */
  restoreEntry: (id: string) => void
  /** Discard this entry, as `discardLatest` does for the latest; the list stays open on the rest. */
  discardEntry: (id: string) => void
  closePicker: () => void
  onKeyDown: (e: React.KeyboardEvent) => void
}

/**
 * A no-op press (nothing typed, nothing stashed) must still never open the
 * browser's "Save page" dialog from the composer, yet a save handler that is
 * active at the same time (a side-panel editor listening on `document`, which
 * skips an event that is already `defaultPrevented`) must still get it. So the
 * default is cancelled at the last stop of the bubble, `window`, after every
 * document-level handler has run. The listener is one-shot and is dropped on
 * the next task if the event never reached it (a handler stopped it).
 */
function suppressSaveDialogAfterOtherHandlers(): void {
  const cancel = (ev: Event) => ev.preventDefault()
  window.addEventListener('keydown', cancel, { once: true })
  setTimeout(() => window.removeEventListener('keydown', cancel), 0)
}

/** Drop a reclaim offer without a re-render when there is none. */
const clearedReclaim = (prev: string[]): string[] => (prev.length === 0 ? prev : [])
const PARKED_CLAIMS_MAX = 32

/** A restored entry this composer answers for. `value` / `blocks` are the
 *  entry as restored, which discard compares; `draft` is what the composer
 *  last held for it, which recognises it back after a failed send or a
 *  session round trip. */
interface RestoreClaim {
  slot: string
  id: string
  value: string
  blocks: PasteBlock[]
  files: string[]
  draft: StashDraft
}

export function usePromptStash({
  slotKey,
  value,
  blocks,
  files = NO_FILES,
  onChange,
  onBlocksChange,
  onFilesChange,
  onReseed,
  inert = false,
  attachmentCount = 0,
  chordLabel,
  touch = false,
  menuGlyph = '⋯',
}: UsePromptStashOptions): PromptStashState {
  // A restored entry remains the safe copy until the restored draft is
  // confirmed delivered or stashed again; edits keep it, and emptying the
  // composer hands it back to the stash. It is hidden only
  // from this hook's count and restore candidates. Slot changes and unmounts
  // deliberately abandon this marker without deleting storage: at worst the
  // user sees a restored draft that is also still stashed, never a lost one.
  const pendingConsumeRef = useRef<RestoreClaim | null>(null)
  /** Entries whose restored draft is in a send that has not settled yet. Hidden
   *  like the pending copy, never deleted until the host confirms delivery. */
  const inFlightRef = useRef(new Set<string>())
  /** A restored draft whose send failed. The host may put its text back in the
   *  composer; once the composer holds exactly that draft again, the entry is
   *  re-armed as the pending copy, so a later confirmed resend removes it and a
   *  re-stash releases it instead of storing a second copy. */
  const returnedClaimRef = useRef<RestoreClaim | null>(null)
  /** Restore claims of sessions this composer left, by slot, kept until it
   *  comes back. Memory only: the entries stay stored either way. */
  const parkedClaimsRef = useRef(new Map<string, RestoreClaim>())
  const claimSlotRef = useRef(slotKey)
  /** The draft on the commit that changed sessions: a host may still show the
   *  session left's draft there and put this one's back after it. */
  const switchDraftRef = useRef<StashDraft | null>(null)
  /** A restore is waiting for the gateway's answer about its files. */
  const probingRef = useRef(false)
  /** The stored list for `slot` minus the pending restored copy and any copy
   *  in flight. Every count and candidate list that is re-read from storage
   *  goes through here, so no site can forget the filter and show the
   *  restored draft as stashed again. */
  const visibleStored = useCallback((slot: string) => {
    const pendingId = pendingConsumeRef.current?.slot === slot
      ? pendingConsumeRef.current.id
      : null
    return loadPromptStash(slot).filter(entry => entry.id !== pendingId && !inFlightRef.current.has(entry.id))
  }, [])
  const countStored = useCallback((slot: string) => visibleStored(slot).length, [visibleStored])
  const [count, setCount] = useState(() => (slotKey ? countStored(slotKey) : 0))
  const [pickerEntries, setPickerEntries] = useState<PromptStashEntry[] | null>(null)
  /** Re-read the count from storage, and the open list with it. */
  const syncStored = useCallback((slot: string) => {
    const list = visibleStored(slot)
    setCount(list.length)
    setPickerEntries(prev => (prev === null ? prev : list.length > 0 ? [...list].reverse() : null))
  }, [visibleStored])
  const closePicker = useCallback(() => setPickerEntries(null), [])
  // The live region announces a DOM change, not a value. A refusal repeated
  // with the same text (two chord presses at the cap) would otherwise be a
  // no-op state update that React bails out of, leaving the text node as it
  // was and the screen reader silent the second time. Each announcement
  // carries a sequence number the region uses as a `key`, so the text node
  // is replaced even when the words are the same.
  const [live, setLive] = useState({ text: '', seq: 0 })
  const setAnnouncement = useCallback((text: string) => {
    // Clearing an already-clear region is still a no-op: it announces
    // nothing and must not cost a render (the slot effect clears on mount).
    setLive(prev => (text === '' && prev.text === '' ? prev : { text, seq: prev.seq + 1 }))
  }, [])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [noticeTone, setNoticeTone] = useState<'ok' | 'warn'>('warn')
  // Keys listed when a stash was refused at the byte budget. The clear removes
  // only these, so a draft another tab stashes after the offer is kept.
  const [reclaimKeys, setReclaimKeys] = useState<string[]>([])
  // The entry the last discard removed, kept in memory only so the user can
  // take the discard back while its notice is showing.
  const [discarded, setDiscarded] = useState<{ slot: string, entry: PromptStashEntry } | null>(null)
  // The draft the current notice was shown against. A notice goes stale on the
  // next edit, but the edit a stash itself makes (clearing the composer) must
  // not wipe the "Draft stashed" confirmation, so the baseline is the draft as
  // the action leaves it, not as it found it.
  const noticeBaseline = useRef({ value, blocks: blocks.length })
  const mounted = useRef(false)
  const currentSlot = useRef(slotKey)
  const currentDraft = useRef<StashDraft>({ value, blocks, files })
  currentSlot.current = slotKey
  currentDraft.current = { value, blocks, files }

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const showNotice = useCallback((text: string, after = { value, blocks: blocks.length }, tone: 'ok' | 'warn' = 'warn') => {
    noticeBaseline.current = after
    setNoticeTone(tone)
    setNotice(text)
  }, [blocks.length, value])

  useEffect(() => {
    if (value !== noticeBaseline.current.value || blocks.length !== noticeBaseline.current.blocks) {
      noticeBaseline.current = { value, blocks: blocks.length }
      setNotice('')
      setError('')
      setReclaimKeys(clearedReclaim)
      setDiscarded(null)
    }
  }, [value, blocks.length])

  useEffect(() => {
    // A restore claim outlives a session round trip: parked under its slot and
    // handed back as a returned claim, re-armed only if that exact draft is in
    // the composer again, so a confirmed send still removes its entry.
    const parked = parkedClaimsRef.current
    const previous = claimSlotRef.current
    claimSlotRef.current = slotKey
    const leaving = pendingConsumeRef.current ?? returnedClaimRef.current
    if (previous && leaving?.slot === previous) {
      parked.delete(previous)
      parked.set(previous, leaving)
      while (parked.size > PARKED_CLAIMS_MAX) parked.delete(parked.keys().next().value as string)
    }
    pendingConsumeRef.current = null
    returnedClaimRef.current = slotKey ? parked.get(slotKey) ?? null : null
    if (slotKey) parked.delete(slotKey)
    switchDraftRef.current = currentDraft.current
    setCount(slotKey ? countStored(slotKey) : 0)
    closePicker()
    setAnnouncement('')
    setError('')
    setNotice('')
    setReclaimKeys(clearedReclaim)
    setDiscarded(null)
  }, [closePicker, countStored, setAnnouncement, slotKey])

  // The list offers drafts for an empty, live composer only.
  useEffect(() => {
    if (inert || attachmentCount > 0 || !isDraftEmpty(value, blocks, files)) closePicker()
  }, [attachmentCount, blocks, closePicker, files, inert, value])

  // Any write to this slot's entries changes the count shown here: another
  // tab's (`storage`, which never fires in the writing document) or another
  // composer's in this tab (`PROMPT_STASH_CHANGED_EVENT`).
  useEffect(() => {
    if (!slotKey) return
    const prefix = promptStashKey(slotKey)
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key.startsWith(prefix)) {
        syncStored(slotKey)
      }
    }
    const onLocal = (e: Event) => {
      const keys = (e as CustomEvent<{ keys?: string[] }>).detail?.keys ?? []
      if (keys.some(key => key.startsWith(prefix))) syncStored(slotKey)
    }
    window.addEventListener('storage', onStorage)
    window.addEventListener(PROMPT_STASH_CHANGED_EVENT, onLocal)
    return () => {
      window.removeEventListener('storage', onStorage)
      window.removeEventListener(PROMPT_STASH_CHANGED_EVENT, onLocal)
    }
  }, [slotKey, syncStored])

  // A claim's draft back in the composer as it left: re-arm its entry. An
  // empty composer, or the draft the session switch found, may still be
  // waiting for the host's restore, so it keeps the claim; any other text
  // means the user moved on, so it drops it.
  useEffect(() => {
    const now = { value, blocks, files }
    const atSwitch = switchDraftRef.current
    const unchangedSinceSwitch = atSwitch !== null && sameDraft(now, atSwitch)
    if (!unchangedSinceSwitch) switchDraftRef.current = null
    const returned = returnedClaimRef.current
    if (!returned) return
    if (returned.slot !== slotKey) { returnedClaimRef.current = null; return }
    if (sameDraft(now, returned.draft)) {
      returnedClaimRef.current = null
      pendingConsumeRef.current = returned
      setCount(countStored(returned.slot))
      return
    }
    if (!unchangedSinceSwitch && !isDraftEmpty(value, blocks, files)) returnedClaimRef.current = null
  }, [blocks, countStored, files, slotKey, value])

  useEffect(() => {
    const pending = pendingConsumeRef.current
    if (!pending || pending.slot !== slotKey) return
    // An edit keeps the stash entry, and the claim's `draft` follows it. The
    // composer's own draft save is debounced and can fail on quota (or never
    // run if the tab dies), so until the draft is safely elsewhere the entry
    // is its only durable copy. An emptied composer is not proof the draft
    // was used: a send path that bypasses
    // `trackSend` (voice auto-submit) clears it optimistically too. So an
    // empty composer only hands the entry back to the stash, where it shows
    // in the count again; nothing is deleted here. Only a confirmed delivery
    // (`trackSend`) or stashing it again (`pendingId`) removes the entry.
    // Whitespace counts as empty, as it does for stash and restore: a draft
    // edited down to spaces must hand the entry back, or restore cannot see it.
    if (!isDraftEmpty(value, blocks, files)) {
      pendingConsumeRef.current = { ...pending, draft: { value, blocks, files } }
      return
    }
    pendingConsumeRef.current = null
    setCount(countStored(pending.slot))
  }, [blocks, countStored, files, slotKey, value])

  const refuseForAttachments = useCallback(() => {
    const message = i18nT('components.promptStash.notice_attachments')
    setAnnouncement(message)
    showNotice(message)
  }, [setAnnouncement, showNotice])

  // Runs inside the stash lock, so the key list is read synchronously. The
  // clear is offered only when deleting the other sessions' drafts makes room.
  const refuseTooLarge = useCallback((slot: string, count: number, entry: PromptStashEntry, releasing: string | null) => {
    const entryBytes = stashEntryWriteBytes(slot, entry)
    const alone = entryBytes > PROMPT_STASH_MAX_BYTES
    const others = alone ? [] : otherSlotsStashKeys(slot)
    const released = releasing ? storedEntryBytes(slot, releasing) : 0
    const roomAfterClear = promptStashBytes() - released - stashKeysBytes(others) + entryBytes <= PROMPT_STASH_MAX_BYTES
    const message = i18nT(alone ? 'components.promptStash.too_large_single' : 'components.promptStash.too_large')
    setCount(count)
    setError('')
    setReclaimKeys(others.length > 0 && roomAfterClear ? others : clearedReclaim)
    setAnnouncement(message)
    showNotice(message)
  }, [setAnnouncement, showNotice])

  const clearOtherSessions = useCallback(() => {
    const keys = reclaimKeys
    if (keys.length === 0) return
    setReclaimKeys(clearedReclaim)
    void removePromptStashKeys(keys).then(() => {
      if (!mounted.current) return
      const message = i18nT('components.promptStash.cleared_others', { count: keys.length })
      setAnnouncement(message)
      showNotice(message, undefined, 'ok')
    })
  }, [reclaimKeys, setAnnouncement, showNotice])

  const stillCurrent = useCallback((operationSlot: string, operation: StashDraft) => (
    mounted.current
    && currentSlot.current === operationSlot
    && sameDraft(currentDraft.current, operation)
  ), [])

  /** Drop a stashed draft. While the composer still holds a restored draft
   *  exactly as it came back, that draft is the one dropped and the composer is
   *  cleared: the user restored it and decided against it. Otherwise it is the
   *  entry restore would return next, and the composer is left alone; copies in
   *  flight are never candidates (`visibleStored`), nor is an edited restored
   *  draft, whose edits exist only in the composer. With `targetId` (the list)
   *  it is that entry, and the composer is left alone. */
  const discardFrom = useCallback((targetId?: string) => {
    if (!slotKey || inert) return
    const operationSlot = slotKey
    const operation = { value, blocks, files }
    void withPromptStashLock(() => {
      if (!stillCurrent(operationSlot, operation)) return
      const pending = pendingConsumeRef.current
      const restoredUnchanged = targetId === undefined
        && pending !== null
        && pending.slot === operationSlot
        && sameDraft({ value: pending.value, blocks: pending.blocks, files: pending.files }, operation)
      const stored = loadPromptStash(operationSlot)
      const list = visibleStored(operationSlot)
      const latest = restoredUnchanged
        ? stored.find(entry => entry.id === pending.id)
        : targetId === undefined ? list[list.length - 1] : list.find(entry => entry.id === targetId)
      if (!latest) { syncStored(operationSlot); return }
      if (!removeStashEntry(operationSlot, latest.id)) {
        setError(i18nT('components.promptStash.discard_failed'))
        setAnnouncement('')
        setNotice('')
        return
      }
      if (restoredUnchanged) {
        pendingConsumeRef.current = null
        onChange('')
        if (operation.blocks.length) onBlocksChange?.([])
        if (operation.files.length) onFilesChange?.([])
        onReseed?.('', [])
      }
      const left = countStored(operationSlot)
      setError('')
      setReclaimKeys(clearedReclaim)
      syncStored(operationSlot)
      setDiscarded({ slot: operationSlot, entry: latest })
      // Like restore: the last draft going says only that, not "0 drafts".
      const message = left === 0
        ? i18nT('components.promptStash.discarded_last')
        : i18nT('components.promptStash.discarded', { count: left })
      setAnnouncement(message)
      showNotice(
        message,
        restoredUnchanged
          ? { value: '', blocks: 0 }
          : { value: operation.value, blocks: operation.blocks.length },
        'ok',
      )
    })
  }, [blocks, countStored, files, inert, onBlocksChange, onChange, onFilesChange, onReseed, setAnnouncement, showNotice, slotKey, stillCurrent, syncStored, value, visibleStored])
  const discardLatest = useCallback(() => discardFrom(), [discardFrom])
  const discardEntry = useCallback((id: string) => discardFrom(id), [discardFrom])

  const undoDiscard = useCallback(() => {
    const taken = discarded
    if (!taken) return
    // `discarded` is the draft's only copy until the re-add succeeds, so it is
    // cleared on success alone: a refused Undo keeps the button and the text.
    void withPromptStashLock(() => {
      if (!mounted.current || currentSlot.current !== taken.slot) return
      // Another tab may have filled the stack since the discard.
      if (loadPromptStash(taken.slot).length >= PROMPT_STASH_MAX || !addStashEntry(taken.slot, taken.entry)) {
        syncStored(taken.slot)
        setError(i18nT('components.promptStash.undo_failed'))
        setAnnouncement('')
        setNotice('')
        return
      }
      setDiscarded(prev => (prev === taken ? null : prev))
      setError('')
      syncStored(taken.slot)
      const message = i18nT('components.promptStash.discard_undone')
      setAnnouncement(message)
      showNotice(message, { value: currentDraft.current.value, blocks: currentDraft.current.blocks.length }, 'ok')
    })
  }, [discarded, setAnnouncement, showNotice, syncStored])

  /** Re-read, decide and mutate under the slot lock. The keyboard handler may
   *  already have read the stack to claim the chord synchronously. */
  const stashFrom = useCallback(() => {
    if (!slotKey) return
    const operationSlot = slotKey
    const operation = { value, blocks, files }
    void withPromptStashLock((locked) => {
      if (!stillCurrent(operationSlot, operation)) return
      const pendingId = pendingConsumeRef.current?.slot === operationSlot
        ? pendingConsumeRef.current.id
        : null
      const storedList = loadPromptStash(operationSlot)
      // The cap counts copies in flight: they still occupy storage, and only
      // the pending copy is released by this write.
      const list = storedList.filter(entry => entry.id !== pendingId)
      if (list.length >= PROMPT_STASH_MAX) {
        setCount(list.length)
        setAnnouncement(i18nT('components.promptStash.full', { max: PROMPT_STASH_MAX }))
        showNotice(i18nT('components.promptStash.notice_full', { max: PROMPT_STASH_MAX }))
        return
      }
      const written = makeStashEntry(operation.value, operation.blocks, Date.now(), operation.files)
      // Size is checked here, not only inside `addStashEntry`, so the refusal
      // can say WHY (the stash is at its byte budget, not browser quota) and
      // what frees room (restore or send a stashed draft). The draft stays.
      if (!stashWriteFits(operationSlot, written, { releasing: pendingId })) {
        refuseTooLarge(operationSlot, list.length, written, pendingId)
        return
      }
      if (!addStashEntry(operationSlot, written, { releasing: pendingId })) {
        setCount(list.length)
        // The error renders as `role="alert"`, which announces on its own; a
        // copy in the polite live region would be spoken a second time.
        setError(i18nT('components.promptStash.save_failed'))
        setAnnouncement('')
        setNotice('')
        return
      }
      // Web Locks make the pre-write byte snapshot authoritative. Without
      // them, another tab can land a different slot between our check and
      // write. Keep that concurrent entry, roll back only ours, and leave this
      // draft in the composer with the size-specific refusal.
      // The pending restored copy is removed just below, so it does not count.
      const releasedBytes = pendingId ? storedEntryBytes(operationSlot, pendingId) : 0
      if (!locked && promptStashBytes() - releasedBytes > PROMPT_STASH_MAX_BYTES) {
        removeStashEntry(operationSlot, written.id)
        refuseTooLarge(operationSlot, list.length, written, pendingId)
        return
      }
      // Browsers without Web Locks can interleave another add after this call's
      // read. Only an interleaved add that pushes the stack past the cap rolls
      // this write back; the pending copy is released below, so it does not count.
      const afterWrite = locked ? null : loadPromptStash(operationSlot)
      if (afterWrite && afterWrite.filter(entry => entry.id !== pendingId).length > PROMPT_STASH_MAX) {
        removeStashEntry(operationSlot, written.id)
        setCount(countStored(operationSlot))
        setAnnouncement(i18nT('components.promptStash.full', { max: PROMPT_STASH_MAX }))
        showNotice(i18nT('components.promptStash.notice_full', { max: PROMPT_STASH_MAX }))
        return
      }
      if (pendingId) {
        pendingConsumeRef.current = null
        removeStashEntry(operationSlot, pendingId)
      }
      returnedClaimRef.current = null
      // Re-read rather than `list.length + 1`: a copy in flight is stored but
      // not shown.
      const nextCount = countStored(operationSlot)
      setError('')
      setCount(nextCount)
      onChange('')
      if (operation.blocks.length) onBlocksChange?.([])
      if (operation.files.length) onFilesChange?.([])
      onReseed?.('', [])
      setAnnouncement(touch
        ? i18nT('components.promptStash.stashed_touch', { count: nextCount, menu: menuGlyph })
        : i18nT('components.promptStash.stashed', { count: nextCount, chord: chordLabel }))
      showNotice(touch
        ? i18nT('components.promptStash.notice_stashed_touch', { menu: menuGlyph })
        : i18nT('components.promptStash.notice_stashed', { chord: chordLabel }), { value: '', blocks: 0 }, 'ok')
    })
  }, [blocks, chordLabel, countStored, files, onBlocksChange, onChange, onFilesChange, onReseed, refuseTooLarge, setAnnouncement, showNotice, slotKey, stillCurrent, touch, value, menuGlyph])

  const stash = useCallback(() => {
    if (!slotKey || inert) return
    if (attachmentCount > 0) { refuseForAttachments(); return }
    if (isDraftEmpty(value, blocks, files)) return
    // Read the stack from storage rather than trusting state: another composer
    // bound to the same slot may have changed it.
    stashFrom()
  }, [attachmentCount, blocks, files, inert, refuseForAttachments, slotKey, stashFrom, value])

  /** Put `entry` into the composer with the files `kept`, naming the files
   *  `dropped` in the notice. `left` is how many drafts stay visible. */
  const putBack = useCallback((
    slot: string, operation: StashDraft, entry: PromptStashEntry, kept: string[], dropped: string[], left: number,
  ) => {
    setPickerEntries(null)
    returnedClaimRef.current = null
    pendingConsumeRef.current = {
      slot,
      id: entry.id,
      value: entry.text,
      blocks: entry.blocks,
      files: kept,
      draft: { value: entry.text, blocks: entry.blocks, files: kept },
    }
    setError('')
    setCount(left)
    // Text first, then blocks: the tokens in the text are what keep the blocks
    // from being pruned as orphans.
    onChange(entry.text)
    if (entry.blocks.length || operation.blocks.length) onBlocksChange?.(entry.blocks)
    if (kept.length || operation.files.length) onFilesChange?.(kept)
    onReseed?.(entry.text, entry.blocks)
    // Restoring the last draft says only that it came back, not "0 drafts".
    const restoredText = dropped.length > 0
      ? i18nT('components.promptStash.restored_dropped', { count: dropped.length, files: fileNames(dropped) })
      : left === 0
        ? i18nT('components.promptStash.restored_last')
        : i18nT('components.promptStash.restored', { count: left })
    setAnnouncement(restoredText)
    // A plain restore fills an empty input with old text; say so on screen,
    // not only in the live region.
    showNotice(
      restoredText,
      { value: entry.text, blocks: entry.blocks.length },
      dropped.length > 0 ? 'warn' : 'ok',
    )
  }, [onBlocksChange, onChange, onFilesChange, onReseed, setAnnouncement, showNotice])

  /** After the gateway answered about `entry`'s files: put the draft back
   *  with the files it still has, if the composer is still as the restore
   *  found it and the entry is still stored and shown. */
  const finishFileRestore = useCallback((slot: string, operation: StashDraft, id: string, dropped: string[]) => (
    withPromptStashLock(() => {
      if (!stillCurrent(slot, operation)) {
        if (mounted.current && currentSlot.current === slot) syncStored(slot)
        return
      }
      const list = visibleStored(slot)
      const entry = list.find(e => e.id === id)
      if (!entry) { syncStored(slot); return }
      const kept = stashEntryFiles(entry).filter(f => !dropped.includes(f))
      if (kept.length > 0 || !isDraftEmpty(entry.text, entry.blocks)) {
        putBack(slot, operation, entry, kept, dropped, list.length - 1)
        return
      }
      // Nothing of the draft is left to put back: the entry goes.
      if (!removeStashEntry(slot, id)) { syncStored(slot); return }
      syncStored(slot)
      setError('')
      const message = i18nT('components.promptStash.restored_nothing_dropped', { count: dropped.length, files: fileNames(dropped) })
      setAnnouncement(message)
      showNotice(message, { value: operation.value, blocks: operation.blocks.length })
    })
  ), [putBack, setAnnouncement, showNotice, stillCurrent, syncStored, visibleStored])

  /** Restore `targetId` (the list's choice), or the latest without one. An
   *  entry with files is put back only once the gateway has answered about
   *  them (`stashedFilesGone`). */
  const restoreFrom = useCallback((targetId?: string) => {
    if (!slotKey || inert || probingRef.current || !isDraftEmpty(value, blocks, files)) return
    if (attachmentCount > 0) { refuseForAttachments(); return }
    const operationSlot = slotKey
    const operation = { value, blocks, files }
    void withPromptStashLock((): PromptStashEntry | null => {
      if (!stillCurrent(operationSlot, operation)) return null
      const list = visibleStored(operationSlot)
      const latest = targetId === undefined ? list[list.length - 1] : list.find(entry => entry.id === targetId)
      // The chosen entry is gone (another tab took it): the composer is left
      // alone and the count is re-read.
      if (!latest && targetId !== undefined) { syncStored(operationSlot); return null }
      if (!latest) {
        setCount(0)
        const emptyText = touch
          ? i18nT('components.promptStash.empty_touch', { menu: menuGlyph })
          : i18nT('components.promptStash.empty', { chord: chordLabel })
        setAnnouncement(emptyText)
        // Neutral tone: an empty press is not a mistake, and the visible line
        // teaches the gesture instead of just saying nothing happened.
        showNotice(emptyText, undefined, 'ok')
        return null
      }
      if (stashEntryFiles(latest).length === 0) {
        putBack(operationSlot, operation, latest, [], [], list.length - 1)
        return null
      }
      setPickerEntries(null)
      probingRef.current = true
      return latest
    }).then(async (withFiles) => {
      if (!withFiles) return
      try {
        const paths = stashEntryFiles(withFiles)
        const gone = await stashedFilesGone(paths)
        await finishFileRestore(operationSlot, operation, withFiles.id, paths.filter(p => gone.has(p)))
      } finally {
        probingRef.current = false
      }
    })
  }, [attachmentCount, blocks, chordLabel, files, finishFileRestore, inert, putBack, refuseForAttachments, setAnnouncement, showNotice, slotKey, stillCurrent, syncStored, touch, value, visibleStored, menuGlyph])
  const restoreLatest = useCallback(() => restoreFrom(), [restoreFrom])
  const restoreEntry = useCallback((id: string) => restoreFrom(id), [restoreFrom])
  const restoreOrList = useCallback(() => {
    if (!slotKey || inert || probingRef.current) return
    if (attachmentCount > 0) { refuseForAttachments(); return }
    if (!isDraftEmpty(value, blocks, files)) {
      const message = i18nT('components.promptStash.menu_restore_has_draft')
      setAnnouncement(message)
      showNotice(message)
      return
    }
    // Several drafts: let the user choose. One comes back at once.
    const visible = visibleStored(slotKey)
    if (visible.length >= 2) { setPickerEntries([...visible].reverse()); return }
    restoreLatest()
  }, [attachmentCount, blocks, files, inert, refuseForAttachments, restoreLatest, setAnnouncement, showNotice, slotKey, value, visibleStored])

  const trackSend = useCallback((send: () => PromptStashSendResult) => {
    const pending = pendingConsumeRef.current
    // With the draft as submitted, edits included: the text a failed send
    // puts back is this one.
    const claim = pending && pending.slot === currentSlot.current ? { ...pending, draft: currentDraft.current } : null
    // Off the restored marker BEFORE the host clears the composer, so that
    // clear is not read as the user discarding the draft. Hidden while the
    // send is unresolved; the host's composer clear is optimistic, not proof.
    if (claim) {
      pendingConsumeRef.current = null
      inFlightRef.current.add(claim.id)
    }
    const result = send()
    if (!claim) return
    const settle = (delivered: boolean) => {
      inFlightRef.current.delete(claim.id)
      if (!delivered && mounted.current && currentSlot.current === claim.slot && pendingConsumeRef.current === null) {
        if (sameDraft(currentDraft.current, claim.draft)) pendingConsumeRef.current = claim
        else returnedClaimRef.current = claim
      }
      void withPromptStashLock(() => {
        // Storage is slot-keyed, so a confirmed delivery is removed even after
        // an unmount or slot switch. Anything else leaves the entry stored and
        // shown again: a failed send's text may exist only in pane state.
        if (delivered) removeStashEntry(claim.slot, claim.id)
        if (mounted.current && currentSlot.current === claim.slot) syncStored(claim.slot)
      })
    }
    const verdict = result as Promise<boolean> | undefined
    if (verdict && typeof verdict.then === 'function') {
      verdict.then(ok => settle(ok === true), () => settle(false))
    } else {
      // No signal from this host: never assume delivery.
      settle(false)
    }
  }, [syncStored])

  const onKeyDown = useCallback((e: React.KeyboardEvent) => {
    if (!slotKey || inert || e.defaultPrevented || !isStashChord(e.nativeEvent)) return
    // A held key auto-repeats. Each repeat sees the draft the previous one
    // left (cleared after a stash, filled after a restore), so acting on it
    // would flip stash/restore for as long as the key is down and land the
    // draft wherever the release happened. A repeat is claimed exactly as the
    // press it repeats would be (no browser save dialog while the key is held)
    // but performs nothing; the one action is the first press's.
    const repeat = e.nativeEvent.repeat
    // A restore waiting on the gateway is this press's answer too: claimed,
    // and nothing more happens until it lands.
    if (probingRef.current) {
      e.preventDefault()
      e.stopPropagation()
      return
    }
    if (attachmentCount > 0) {
      // A refusal is still ours: the user meant the stash, not the browser.
      e.preventDefault()
      e.stopPropagation()
      if (!repeat) refuseForAttachments()
      return
    }
    const list = loadPromptStash(slotKey)
    const plan = planStashChord(isDraftEmpty(value, blocks, files), list.length)
    // A press that stashes, restores or is refused at the cap is ours alone:
    // no browser save dialog, no document-level save.
    if (plan !== 'none') {
      e.preventDefault()
      e.stopPropagation()
    } else {
      suppressSaveDialogAfterOtherHandlers()
    }
    if (repeat) return
    // The chord takes only the one-or-list choice from restoreOrList; its guards above are a subset of that function's.
    if (plan === 'restore') { restoreOrList(); return }
    if (plan === 'none') { restoreLatest(); return }
    stashFrom()
  }, [attachmentCount, blocks, files, inert, refuseForAttachments, restoreLatest, restoreOrList, slotKey, stashFrom, value])

  const full = count >= PROMPT_STASH_MAX
  const draftEmpty = isDraftEmpty(value, blocks, files)
  // The composer holds a restored draft exactly as it came back, so discard
  // has a target even when nothing else is stashed.
  const pendingNow = pendingConsumeRef.current
  const restoredInComposer = pendingNow !== null
    && pendingNow.slot === slotKey
    && sameDraft({ value: pendingNow.value, blocks: pendingNow.blocks, files: pendingNow.files }, { value, blocks, files })
  const stashDisabledReason: PromptStashDisabledReason = attachmentCount > 0
    ? 'attachments'
    : full
      ? 'full'
      : draftEmpty
        ? 'empty'
        : null
  return {
    count,
    full,
    canStash: !inert && !draftEmpty && attachmentCount === 0 && !full,
    stashDisabledReason,
    canRestore: !inert && draftEmpty && count > 0 && attachmentCount === 0,
    announcement: live.text,
    announcementKey: live.seq,
    error,
    notice,
    noticeTone,
    stash,
    restoreLatest,
    canRestoreOrList: !inert && count > 0,
    restoreOrList,
    trackSend,
    reclaimCount: reclaimKeys.length,
    clearOtherSessions,
    canDiscard: !inert && (count > 0 || restoredInComposer),
    discardLatest,
    canUndoDiscard: discarded !== null && discarded.slot === slotKey,
    undoDiscard,
    pickerEntries,
    restoreEntry,
    discardEntry,
    closePicker,
    onKeyDown,
  }
}
