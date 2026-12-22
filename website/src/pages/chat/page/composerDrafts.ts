import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'

import type { ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import { PANE_DICTATION_SCOPE, clearDictated, isDictated, markDictated, noteComposerEdit } from '../../../chat-core/composer/dictationProvenance'
import type { MessageQuote } from '../../../chat-core/composer/messageQuote'
import type { RootState } from '../../../store'
import { DRAFT_SAVE_DEBOUNCE_MS, loadDrafts, saveDrafts as persistDrafts, setDraft, appendTypedText, mergeIntoDraft, putFirstInDraft, trimTrailingNewlines, typedDuringCreate } from '../../../utils/chatDrafts'
import { hasMainComposer, joinDraft, registerMainComposer } from '../../../utils/composerRestore'
import { noteComposerDraftPresence } from '../../../utils/composerDraftPresence'
import { loadFileDrafts, saveFileDrafts as persistFileDrafts, setFileDraft } from '../../../utils/chatFileDrafts'
import { loadFileTokenDrafts, saveFileTokenDrafts as persistFileTokenDrafts } from '../../../utils/chatFileTokenDrafts'
import { loadPasteDrafts, pasteDraftsSaveFailed, savePasteDrafts as persistPasteDrafts, setPasteDraft } from '../../../utils/chatPasteDrafts'
import { loadSessionRefDrafts, saveSessionRefDrafts as persistSessionRefDrafts, setSessionRefDraft } from '../../../utils/chatSessionRefDrafts'
import { PREFILL_STORAGE_KEY } from '../../../utils/navIntent'
import { isExternalPrefill, markExternalPrefill } from '../../../utils/externalPrefill'
import { type PasteBlock, carryPastes, mergeCarriedDraft, pruneBlocks as pruneBlocksUtil } from '../../../utils/pasteTokens'
import { type PaneDraft, type PaneDraftHost, textPrint, writePaneDraft } from '../../../utils/chatPaneDrafts'
import { forgetSendRecovery } from '../../../utils/sendRecoveryStore'
import { onSlotUploadFailureHeld, takeSlotUploadFailure } from '../../../utils/slotUploadFailures'
import type { SessionRef } from '../../../utils/sessionRefs'
import type { useKnowledgeFetch } from '../useKnowledgeFetch'
import type { ComposerStaging } from './composerStaging'
import { safeGetSessionItem } from '../../../utils/safeStorage'

/**
 * Per-slot composer drafts: the four stores (text, staged files, collapsed
 * pastes, session references), their persistence, and the slot-switch
 * lifecycle that saves the outgoing slot's composer and restores the incoming
 * one, and the loan of a chat's draft to the Split View pane showing it.
 *
 * ChatPage calls these hooks at the positions the inline code held, because
 * React runs effects in declaration order and that order is the contract: the
 * draft commit (`ComposerDraftSync`, a child, so its effect runs first) writes
 * the text against the slot the composer still belongs to, then the
 * slot-change restore below runs, then the staged-resource persist effects
 * (`useStagedDraftPersistence`), then the composer-key advance.
 */

/** What the composer has staged besides text (file paths and session-ref keys),
 *  for the create-carry check below: only a text-only draft carries. */
const stagedIdentity = (files: readonly string[] | undefined, sessions: readonly SessionRef[] | undefined) =>
  JSON.stringify([files ?? [], (sessions ?? []).map(r => r.key)])
const NOTHING_STAGED = stagedIdentity(undefined, undefined)

/** The per-slot draft stores, loaded once per mount, and their persistence. */
export function useComposerDraftStores() {
  const drafts = useRef<Record<string, string>>(null!)
  if (drafts.current === null) drafts.current = loadDrafts()
  const fileDrafts = useRef<Record<string, string[]>>(null!)
  if (fileDrafts.current === null) fileDrafts.current = loadFileDrafts()
  // Per-slot collapsed-paste blocks backing the `[ Paste #N · M lines ]` tokens
  // in `input`. Persisted (localStorage, same TTL as text drafts) so the chip
  // survives slot switches / refresh instead of degrading to literal text.
  const pasteDrafts = useRef<Record<string, PasteBlock[]>>(null!)
  if (pasteDrafts.current === null) pasteDrafts.current = loadPasteDrafts()
  // Per-slot session references staged by dragging a session onto this pane.
  // Persisted (sessionStorage) so a slot switch restores the refs belonging to
  // the slot being shown — which is also what stops one slot's staged refs from
  // smearing onto another.
  const sessionRefDrafts = useRef<Record<string, SessionRef[]>>(null!)
  if (sessionRefDrafts.current === null) sessionRefDrafts.current = loadSessionRefDrafts()
  const saveDraftsTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const saveDrafts = useCallback(() => {
    const textStored = persistDrafts(drafts.current)
    const filesStored = persistFileDrafts(fileDrafts.current)
    persistPasteDrafts(pasteDrafts.current)
    persistSessionRefDrafts(sessionRefDrafts.current)
    persistFileTokenDrafts(pickedFileTokens.current)
    return textStored && filesStored
  }, [])
  const saveDraftsDebounced = useCallback(() => {
    if (saveDraftsTimer.current) clearTimeout(saveDraftsTimer.current)
    saveDraftsTimer.current = setTimeout(() => { saveDraftsTimer.current = null; saveDrafts() }, DRAFT_SAVE_DEBOUNCE_MS)
  }, [saveDrafts])
  const flushDrafts = useCallback(() => {
    if (saveDraftsTimer.current) { clearTimeout(saveDraftsTimer.current); saveDraftsTimer.current = null }
    saveDrafts()
  }, [saveDrafts])
  // Exact `@rel` composer token recorded per PICKER-PICKED file, so the file
  // chip's remove control can strip precisely the token the pick inserted —
  // the same remove contract folder chips have. Uploaded/dropped files never
  // get an entry (they have no token), so their remove stays state-only. A
  // ref, not state: it never drives rendering. Entries die with their chip.
  //
  // Keyed by SLOT first, then absolute path, then an ARRAY of every `@rel`
  // alias ever recorded for that path in this slot (`pickedFileTokens.current
  // [slot][absPath] = ['@src/main.ts', '@main.ts']`) -- five review rounds on
  // progressively narrower shapes each found a different way the previous
  // shape lost information:
  //  1-3. A flat, path-only `Record<absPath, token>` let a DIFFERENT slot's
  //     pick/send/staging corrupt this slot's entry through the shared key.
  //     Moot once each slot owns its own sub-map, reachable ONLY through
  //     composerSlotRef -- a foreign slot's entry can never be read as this
  //     slot's own.
  //  4-5. Even slot-scoped, a single STRING per path only remembers the LAST
  //     alias recorded. If the slot's project changes and the same file gets
  //     a SECOND `@rel` alias (a fresh pick, or an already-typed mention in
  //     the new form), the second pick overwrote the first alias outright --
  //     deleting the NEW alias then unstaged the file even though the text
  //     still carried the ORIGINAL alias untouched. An array keeps every
  //     alias ever recorded; the file counts as mentioned if ANY of them is
  //     still in the text, and unstages only once NONE are.
  // Producer/consumer seam table (every site that writes or reads this map;
  // keep it current -- it is the one place the full population is enumerated):
  //   record:   recordSlotToken (file pick / typed-mention adoption)
  //   restore:  mergeSlotTokens <- transport-failure, queued-cancel stash,
  //             create-failure (all three recovery arms restore aliases)
  //   clear:    send-clear (captures sentSlotTokens first), slot teardown,
  //             a Split View keep (a file the pane unstaged or whose mention
  //             it took out)
  //   read:     reconciliation effect, insertion clamp,
  //             remove-chip strip, send-boundary replaceTokens
  //   persist:  saveDrafts writes it beside fileDrafts (chatFileTokenDrafts,
  //             sessionStorage) and mount / the slot-switch rehydrate load it,
  //             so a reloaded chip keeps its aliases
  //   outside:  steer
  //             (attachments discarded by design), split-view pane (no
  //             alias consumer -- see ChatPane's restoreDraft adapter)
  const pickedFileTokens = useRef<Record<string, Record<string, string[]>>>(null!)
  if (pickedFileTokens.current === null) pickedFileTokens.current = loadFileTokenDrafts()
  return { drafts, fileDrafts, pasteDrafts, sessionRefDrafts, pickedFileTokens, saveDraftsTimer, saveDrafts, saveDraftsDebounced, flushDrafts }
}

export type ComposerDraftStores = ReturnType<typeof useComposerDraftStores>

interface SplitPaneDraftsOptions {
  /** The slot the last slot-change restore put in the composer. */
  prevSlot: MutableRefObject<string | null>
  composerSlotRef: MutableRefObject<string | null>
  inputRef: MutableRefObject<string>
  setInput: ComposerDraftStore['set']
  stores: ComposerDraftStores
  staging: ComposerStaging
  /** The whole-message quote staged in the page's composer, for the slot it shows. */
  quote: MessageQuote | null
  knowledgeFetchRef: MutableRefObject<ReturnType<typeof useKnowledgeFetch>>
  /** A widget's text, which the page's next send tags as the widget's (`composerSend`). */
  widgetPrefillRef: MutableRefObject<string | null>
}

const sameList = <T,>(a: readonly T[], b: readonly T[]) => a.length === b.length && a.every((x, i) => x === b[i])
const sameDraft = (a: PaneDraft, b: PaneDraft) => a.text === b.text && sameList(a.files, b.files) && sameList(a.pastes, b.pastes)

interface Gained { first: string; text: string; files: string[]; pastes: PasteBlock[] }

/** What `cur` holds that `base` did not: the text put in front of it (a
 *  palette `@prompt` goes first) and after it, less the line breaks that
 *  joined them, new files and paste blocks. While `cur` starts with `put`, the
 *  text the main composer noted putting in front, `base` is looked for after
 *  it: an empty `base` has no position that tells a front insert from an
 *  append. Otherwise where `base` sits in `cur` splits the two. When `cur` no
 *  longer holds `base`'s text, all of it counts as added, so nothing is lost.
 *  A page-side append trims `base`'s trailing line breaks (`mergeIntoDraft`)
 *  or all its trailing white space (a widget's text), so `base` is looked for
 *  without them too. Null when nothing was added. */
function gainedSince(cur: PaneDraft, base: PaneDraft, put: string): Gained | null {
  const was = [base.text, trimTrailingNewlines(base.text), base.text.trimEnd()].find(t => cur.text.includes(t)) ?? base.text
  const at = put && cur.text.startsWith(put) ? cur.text.indexOf(was, put.length)
    : cur.text.startsWith(was) ? 0
    : cur.text.endsWith(was) ? cur.text.length - was.length : cur.text.indexOf(was)
  const first = at > 0 ? cur.text.slice(0, at).replace(/\n+$/, '') : ''
  const text = at < 0 ? cur.text : cur.text.slice(at + was.length).replace(/^\n+/, '')
  const files = cur.files.filter(f => !base.files.includes(f))
  const held = new Set(base.pastes.map(b => b.id))
  const pastes = cur.pastes.filter(b => !held.has(b.id))
  return first.trim() || text.trim() || files.length ? { first, text, files, pastes } : null
}

/** Two gains in the order the page got them: the later front text in front,
 *  the later rest after, files and paste blocks once. */
function joinGained(a: Gained | undefined, b: Gained | null): Gained | null {
  if (!a || !b) return a ?? b
  return {
    first: putFirstInDraft(a.first, b.first),
    text: mergeIntoDraft(a.text, b.text),
    files: [...a.files, ...b.files.filter(f => !a.files.includes(f))],
    pastes: [...a.pastes, ...b.pastes.filter(p => !a.pastes.some(q => q.id === p.id))],
  }
}

/** `draft` with `gained` merged in: its front text first and the rest after,
 *  blocks re-numbered past the held ones, files added once. */
function withGained(draft: PaneDraft, gained: Gained): PaneDraft {
  const head = carryPastes(gained.first, pruneBlocksUtil(gained.first, gained.pastes), draft.pastes)
  const tail = carryPastes(gained.text, pruneBlocksUtil(gained.text, gained.pastes), head.pastes)
  const body = gained.text ? mergeCarriedDraft(draft.text, tail) : draft.text
  return {
    text: gained.first ? putFirstInDraft(body, head.text) : body,
    files: [...draft.files, ...gained.files.filter(f => !draft.files.includes(f))],
    pastes: tail.pastes,
  }
}

/**
 * The page's unsent drafts and its Split View panes. A pane opening a chat
 * shows the page's draft of it (the returned host's `lend`), and while it is
 * open keeps that draft current here (`keep`): the page's stores, which
 * survive a tab close and a crash, stay the one saved copy, and the page's own
 * composer holds the same draft once the split closes. Anything the page
 * gains on its own meanwhile (a palette insert, a send handed back, an upload
 * landing) is merged in, never overwritten, and the merged draft is returned
 * for the pane to show. Text the page puts in front (a palette `@prompt`) is
 * noted where it is put (`putFirst`). The pane keeps no `@` aliases, so a keep
 * drops the page's for a file the pane unstaged or whose mention it took out.
 * A command the pane ran after handing its draft back leaves it (`drop`), and
 * a send it made then that is handed back joins it (`restore`).
 *
 * A draft with a session reference, a whole-message quote or a knowledge
 * selection staged is not lent: a send from the pane would leave it behind,
 * staged for the page's next message. Nor is text a link put in the composer,
 * or a widget's text: the pane's send does not ask to review the one
 * (utils/externalPrefill) or tag the other as the widget's, so while such text
 * is in the page, what it gains is saved but not shown in the pane. A
 * dictated draft is lent with its dictation record, and the page's record
 * follows the pane's back. A draft handed back (closing the pane, or at
 * pagehide) that its stores refused parks in the pane's store too, as this
 * page's copy is in memory only and a reload loses it. While this page lives,
 * that copy is the newer one, so the next pane leaves the park, unless the park
 * grew from it while the page kept that copy (`ownsPark`);
 * once it is gone, the park names the saved text it supersedes (`over`), and a
 * pane shows it in that text's place.
 */
export function useSplitPaneDrafts({ prevSlot, composerSlotRef, inputRef, setInput, stores, staging, quote, knowledgeFetchRef, widgetPrefillRef }: SplitPaneDraftsOptions): PaneDraftHost & { putFirst: (slot: string, text: string) => void; paneWrites: () => number } {
  const { drafts, fileDrafts, pasteDrafts, sessionRefDrafts, pickedFileTokens, saveDrafts } = stores
  const { stagedNowRef, pendingFilesRef, pasteBlocksRef, readPasteBlocks, installPasteBlocks, setPendingFiles } = staging
  // The live composer holds `slot`'s draft: the restore ran for it and no switch is pending.
  const showing = useCallback((slot: string) => prevSlot.current === slot && composerSlotRef.current === slot, [prevSlot, composerSlotRef])
  // How many pane drafts went into the live composer: a page create carries none of them.
  const liveWrites = useRef(0)
  const paneWrites = useCallback(() => liveWrites.current, [])
  // Whether the saved copy now holds `draft`; `live` puts it in the composer too.
  // `was`: the files the page's copy staged. One the page unstaged itself keeps its aliases.
  const write = useCallback((slot: string, draft: PaneDraft, was: readonly string[], live: boolean): boolean => {
    setDraft(drafts.current, slot, draft.text)
    setFileDraft(fileDrafts.current, slot, draft.files)
    setPasteDraft(pasteDrafts.current, slot, draft.pastes)
    const aliases = pickedFileTokens.current[slot] ?? {}
    for (const [path, tokens] of Object.entries(aliases)) if (draft.files.includes(path) ? !tokens.some(t => draft.text.includes(t)) : was.includes(path)) delete aliases[path]
    const stored = saveDrafts() && !pasteDraftsSaveFailed()
    if (!live) return stored
    liveWrites.current += 1
    // The refs first: a flush in this same commit (the slot-change save, pagehide) reads them before a render.
    inputRef.current = draft.text
    pendingFilesRef.current = draft.files
    pasteBlocksRef.current = draft.pastes
    stagedNowRef.current = { ...stagedNowRef.current, files: draft.files, pastes: draft.pastes }
    setInput(draft.text)
    installPasteBlocks(draft.pastes)
    setPendingFiles(draft.files)
    return stored
  }, [drafts, fileDrafts, pasteDrafts, pickedFileTokens, saveDrafts, inputRef, pendingFilesRef, pasteBlocksRef, stagedNowRef, setInput, installPasteBlocks, setPendingFiles])
  const read = useCallback((slot: string, live: boolean): PaneDraft => (live
    ? { text: inputRef.current, files: stagedNowRef.current.files, pastes: readPasteBlocks() }
    : { text: drafts.current[slot] ?? '', files: fileDrafts.current[slot] ?? [], pastes: pasteDrafts.current[slot] ?? [] }),
  [inputRef, stagedNowRef, readPasteBlocks, drafts, fileDrafts, pasteDrafts])
  // Per lent chat: the draft the page held after the lend or the last keep, what it put in
  // front since, and what it gained that the pane is not shown (`held`).
  const lent = useRef(new Map<string, { base: PaneDraft; first: string; held?: Gained }>())
  // True from this page's unmount on: deleting the page, React runs its layout
  // cleanups before its children's, so a pane inside it sees it when it hands back.
  const leaving = useRef(false)
  useLayoutEffect(() => { leaving.current = false; return () => { leaving.current = true } }, [])
  // Per chat: what a refused hand-back parked in the pane's store while this page lives.
  const parks = useRef(new Map<string, PaneDraft>())
  // `older`: the pane's park is the one noted here. `newer`: it grew at its end from it (a late arrival,
  // or a pane the page lent nothing typing on) while the page's copy, just lent, is still the noted one.
  const ownsPark = useCallback((slot: string, parked: PaneDraft): 'older' | 'newer' | null => {
    const back = parks.current.get(slot)
    parks.current.delete(slot)
    if (!back) return null
    const ids = (d: PaneDraft) => d.pastes.map(b => b.id)
    const same = (d: PaneDraft) => d.text === back.text && sameList(d.files, back.files) && sameList(ids(d), ids(back))
    if (same(parked)) return 'older'
    const base = lent.current.get(slot)?.base
    const grew = parked.text.startsWith(back.text) && back.files.every(f => parked.files.includes(f)) && ids(back).every(id => ids(parked).includes(id))
    return grew && !!base && same(base) ? 'newer' : null
  }, [])
  // Whether `text` holds the widget's text the page's next send would tag.
  const widgetIn = useCallback((text: string) => !!widgetPrefillRef.current && text.includes(widgetPrefillRef.current), [widgetPrefillRef])
  const lend = useCallback((slot: string): PaneDraft | null => {
    const live = showing(slot)
    if ((live ? stagedNowRef.current.sessions : sessionRefDrafts.current[slot] ?? []).length || (live && quote) || knowledgeFetchRef.current.pendingFor(slot) || isExternalPrefill(slot)) return null
    const draft = read(slot, live)
    if (widgetIn(draft.text)) return null
    lent.current.set(slot, { base: draft, first: '' })
    // The pane's record starts as the page's for the lent draft: one left from an earlier loan does not carry over.
    if (draft.text && isDictated(slot)) markDictated(slot, PANE_DICTATION_SCOPE)
    else clearDictated(slot, PANE_DICTATION_SCOPE)
    return draft
  }, [showing, stagedNowRef, sessionRefDrafts, quote, knowledgeFetchRef, read, widgetIn])
  const putFirst = useCallback((slot: string, text: string) => {
    const loan = lent.current.get(slot)
    if (loan) loan.first = putFirstInDraft(loan.first, text)
  }, [])
  const keep = useCallback((slot: string, draft: PaneDraft, done = false, park = done) => {
    const loan = lent.current.get(slot)
    if (!loan) return { shown: null, stored: false }
    const live = showing(slot)
    const cur = read(slot, live)
    const gained = joinGained(loan.held, gainedSince(cur, loan.base, loan.first))
    const next = gained ? withGained(draft, gained) : draft
    // While a link's text (marked) or a widget's is in the page, what the page gains is saved
    // with the draft but held back from the pane, whose send neither asks to review nor tags it.
    const hold = !!gained && (isExternalPrefill(slot) || widgetIn(cur.text))
    const shown = gained && !hold ? next : null
    // What the page's stores refuse as the pane hands its draft back parks in the pane's store,
    // as a reload loses the page's in-memory copy. The park is the saved copy only as this page
    // unmounts and takes its copy along; while this page lives, its copy is the newer one.
    // It names the text the stores hold after this write: the text a reloaded page lends.
    const saved = write(slot, next, cur.files, live && !sameDraft(next, cur))
    const back = park && !saved ? { ...(hold ? draft : next), applied: draft.applied, over: textPrint(loadDrafts()[slot] ?? '') } : null
    const parked = !!back && writePaneDraft(slot, back)
    // Noted even when sessionStorage refused it too: the pane store's in-memory mirror holds it.
    // Once stored, the page's copy is the newest: a park noted at an earlier pagehide was taken back at pageshow.
    if (back && !leaving.current) parks.current.set(slot, back)
    else if (saved) parks.current.delete(slot)
    const stored = saved || (parked && leaving.current)
    // Once a saved copy holds the recovered sends' text, their records retire.
    if (stored) for (const id of draft.applied ?? []) forgetSendRecovery(slot, id)
    // The page's dictation record follows the pane's, which knows whether its words are still in it.
    if (isDictated(slot, PANE_DICTATION_SCOPE)) markDictated(slot)
    else clearDictated(slot)
    if (done) {
      lent.current.delete(slot)
      // The words leave the pane with the loan; a later lend marks it again.
      clearDictated(slot, PANE_DICTATION_SCOPE)
    } else lent.current.set(slot, { base: next, first: '', held: (hold && gained) || undefined })
    return { shown, stored }
  }, [showing, read, write, widgetIn])
  // Once this page is gone its maps are stale, and a save of them would overwrite
  // newer drafts: a drop then edits only the stored text, as `keepInComposer` does.
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const drop = useCallback((slot: string, text: string): boolean => {
    if (!mounted.current) {
      const stored = loadDrafts()
      if ((stored[slot] ?? '').trim() !== text) return false
      setDraft(stored, slot, '')
      clearDictated(slot)
      return persistDrafts(stored)
    }
    const live = showing(slot)
    const cur = read(slot, live)
    if (cur.text.trim() !== text) return false
    write(slot, { text: '', files: cur.files, pastes: [] }, cur.files, live)
    clearDictated(slot)
    return true
  }, [showing, read, write])
  // A payload handed back once the loan ended (a refused send) joins the page's copy as
  // `mergePaneDraft` joins a park: appended, blocks re-numbered, files added once.
  const restore = useCallback((slot: string, back: PaneDraft): boolean => {
    const join = (cur: PaneDraft): PaneDraft => {
      const carried = carryPastes(back.text, back.pastes, cur.pastes)
      return { text: back.text ? mergeCarriedDraft(cur.text, carried) : cur.text, files: [...cur.files, ...back.files.filter(f => !cur.files.includes(f))], pastes: carried.pastes }
    }
    // The text last: a refused save never leaves a chip whose block is missing.
    const persist = (t: Record<string, string>, f: Record<string, string[]>, p: Record<string, PasteBlock[]>) => persistPasteDrafts(p) && persistFileDrafts(f) && persistDrafts(t)
    if (mounted.current) {
      const live = showing(slot)
      const was = read(slot, false)
      const cur = read(slot, live)
      const next = join(cur)
      setDraft(drafts.current, slot, next.text)
      setFileDraft(fileDrafts.current, slot, next.files)
      setPasteDraft(pasteDrafts.current, slot, next.pastes)
      // Stored first, shown only once stored: what the stores refuse goes to the pane's store instead.
      if (!persist(drafts.current, fileDrafts.current, pasteDrafts.current)) {
        setDraft(drafts.current, slot, was.text)
        setFileDraft(fileDrafts.current, slot, was.files)
        setPasteDraft(pasteDrafts.current, slot, was.pastes)
        saveDrafts()
        return false
      }
      // Its aliases follow the restored files; `live` puts the draft in the composer too.
      write(slot, next, cur.files, live)
    } else {
      // A chat page mounted since owns the stored drafts and would overwrite this write with its own copy.
      if (hasMainComposer()) return false
      const texts = loadDrafts()
      const files = loadFileDrafts()
      const pastes = loadPasteDrafts()
      const next = join({ text: texts[slot] ?? '', files: files[slot] ?? [], pastes: pastes[slot] ?? [] })
      setDraft(texts, slot, next.text)
      setFileDraft(files, slot, next.files)
      setPasteDraft(pastes, slot, next.pastes)
      if (!persist(texts, files, pastes)) return false
    }
    for (const id of back.applied ?? []) forgetSendRecovery(slot, id)
    // A dictated send handed back marks the pane's record; its words are the page's now, so the record moves.
    if (isDictated(slot, PANE_DICTATION_SCOPE)) {
      markDictated(slot)
      clearDictated(slot, PANE_DICTATION_SCOPE)
    }
    return true
  }, [showing, read, write, drafts, fileDrafts, pasteDrafts, saveDrafts])
  return useMemo(() => ({ lend, keep, drop, ownsPark, restore, putFirst, paneWrites }), [lend, keep, drop, ownsPark, restore, putFirst, paneWrites])
}

interface ComposerDraftLifecycleOptions {
  activeSlot: string | null
  stores: ComposerDraftStores
  /** `useSplitPaneDrafts`' note of text put in front of a chat's draft. */
  putFirst: (slot: string, text: string) => void
  /** `useSplitPaneDrafts`' count of pane drafts written into the live composer. */
  paneWrites: () => number
  /** Declared just before this hook: its state and refs, never its effects. */
  staging: ComposerStaging
  /** Outgoing-slot flush key, advanced inside the slot-change effect. */
  prevSlot: MutableRefObject<string | null>
  /** The slot the live composer state belongs to (advanced by `useStagedDraftPersistence`). */
  composerSlotRef: MutableRefObject<string | null>
  inputRef: MutableRefObject<string>
  setInput: ComposerDraftStore['set']
  /** StrictMode guard for the prefill hand-off; see ChatPage's note on it. */
  consumedPrefillRef: MutableRefObject<string | null>
  foregroundCreateId: RootState['chat']['foregroundCreateId']
  foregroundCreateIdRef: MutableRefObject<RootState['chat']['foregroundCreateId']>
  lastCreatedActivationRef: MutableRefObject<RootState['chat']['lastCreatedActivation']>
  knowledgeFetchRef: MutableRefObject<ReturnType<typeof useKnowledgeFetch>>
  raisePrefillHint: () => void
  setPrefillHint: Dispatch<SetStateAction<boolean>>
  setActionError: Dispatch<SetStateAction<{ title?: string; message: string; preserveOnSwitch?: boolean } | null>>
}

/**
 * The composer's per-commit and per-switch draft bookkeeping: the draft-commit
 * sink, the create-carry, the slot-switch save/restore (which also consumes the
 * keyed prefill hand-off), and the unmount / tab-close flushes.
 */
export function useComposerDraftLifecycle({
  activeSlot,
  stores,
  putFirst,
  paneWrites,
  staging,
  prevSlot,
  composerSlotRef,
  inputRef,
  setInput,
  consumedPrefillRef,
  foregroundCreateId,
  foregroundCreateIdRef,
  lastCreatedActivationRef,
  knowledgeFetchRef,
  raisePrefillHint,
  setPrefillHint,
  setActionError,
}: ComposerDraftLifecycleOptions) {
  const { drafts, fileDrafts, pasteDrafts, sessionRefDrafts, pickedFileTokens, saveDraftsTimer, saveDraftsDebounced, flushDrafts } = stores
  const {
    stagedNowRef, pendingFilesRef, pasteBlocksRef, pendingSessionsRef,
    setPendingFiles, setPasteBlocks, setPendingSessions, setUploadError,
  } = staging
  // Persist the composer text against the slot it BELONGS to (composerSlotRef),
  // not the live activeSlot (see the composerSlotRef note in composerHost.ts).
  // The draft key is composerSlotRef, which a ref does not need to be a
  // dependency of; the slot-change effect below handles the transition.
  // Runs from `ComposerDraftSync`'s effect, a child of this page, so it lands
  // before this page's own effects in the same commit: ahead of the slot-change
  // and composerSlotRef-advance effects, which is what keeps a keystroke batched
  // with a switch on the slot it was typed in.
  // Set by the file-chip reconciliation (composerFileMentions'
  // useFileMentionActions); called on every committed draft text.
  const reconcileFileChipsRef = useRef<((text: string) => void) | null>(null)
  const onComposerDraftCommit = useCallback((text: string) => {
    inputRef.current = text
    const s = composerSlotRef.current
    if (s) { setDraft(drafts.current, s, text); noteComposerDraftPresence(s, text); saveDraftsDebounced() }
    // Keyed exactly like the draft above: an emptied composer holds no dictated
    // words, so the slot's next message starts unmarked.
    noteComposerEdit(s, text)
    reconcileFileChipsRef.current?.(text)
  }, [saveDraftsDebounced, inputRef, composerSlotRef, drafts])
  // Create-carry. The composer stays bound to the old slot until a create
  // resolves, so anything typed in that window (a fast typist after the new-chat
  // shortcut, or a click into the composer while the POST is slow) lands in the
  // OLD slot's draft, and the activation then restores the new slot's empty draft
  // over it: the text vanishes. Snapshot the composer when a create starts; the
  // slot-change effect below moves only what was typed since into the new slot
  // and puts the old slot's draft back as it was. Declared after the persist
  // effect above, so `inputRef` already reflects a composer cleared in the same
  // commit (the send path clears it before its create), and before the
  // slot-change effect, which consumes the snapshot.
  // Snapshots are kept per create requestId, so overlapping creates (two quick
  // shortcut presses) each keep their own, and an activation consumes only the
  // one its own create took. The snapshot also records the staged attachments
  // and session refs: if any are staged when the create starts or when it
  // activates, the carry is skipped and the whole draft stays together in the
  // old session, as it did before the carry existed, rather than moving the
  // text without its files.
  // `dictated` is the origin's dictation record when the create started: the
  // origin keeps it only for a dictated draft from before the create.
  // `paneWrites`: what a Split View pane wrote into the live composer since (its typing, with
  // what the page gained merged in) is the origin chat's, so a create that saw one carries nothing.
  type CreateCarry = { origin: string | null; baseline: string; staged: string; dictated: boolean; paneWrites: number }
  const createCarryRef = useRef<Map<string, CreateCarry>>(new Map())
  // Creates that write their own composer content and must never carry: the
  // Slack-link token flow sets its prompt with setInput and auto-sends it, so
  // carried text would be overwritten or sent. Typed text stays in the old
  // session's draft for those, as on main.
  const noCarryCreateIdsRef = useRef<Set<string>>(new Set())
  // The slot-change effect below puts a failure held for a chat that was off
  // screen into the upload banner. Taking it removes it, so a same-slot replay
  // of that effect (StrictMode) reuses this record instead of clearing the banner.
  const heldFailureRef = useRef<{ slot: string | null; message: string }>({ slot: null, message: '' })
  useEffect(() => {
    if (foregroundCreateId && !noCarryCreateIdsRef.current.has(foregroundCreateId)) {
      createCarryRef.current.set(foregroundCreateId, {
        origin: composerSlotRef.current, baseline: inputRef.current, staged: stagedIdentity(stagedNowRef.current.files, stagedNowRef.current.sessions),
        dictated: isDictated(composerSlotRef.current), paneWrites: paneWrites(),
      })
    }
  }, [foregroundCreateId, composerSlotRef, inputRef, stagedNowRef, paneWrites])
  // Per-slot draft: save current → restore target (persisted to localStorage)
  useEffect(() => {
    // Re-hydrate from localStorage — only pull in keys we don't already have
    // in-memory, so unflushed drafts from rapid slot switches aren't clobbered.
    const stored = loadDrafts()
    for (const [k, v] of Object.entries(stored)) { if (!(k in drafts.current)) drafts.current[k] = v }
    const storedFiles = loadFileDrafts()
    for (const [k, v] of Object.entries(storedFiles)) { if (!(k in fileDrafts.current)) fileDrafts.current[k] = v }
    const storedFileTokens = loadFileTokenDrafts()
    for (const [k, v] of Object.entries(storedFileTokens)) { if (!(k in pickedFileTokens.current)) pickedFileTokens.current[k] = v }
    const storedPastes = loadPasteDrafts()
    for (const [k, v] of Object.entries(storedPastes)) { if (!(k in pasteDrafts.current)) pasteDrafts.current[k] = v }
    const storedSessionRefs = loadSessionRefDrafts()
    for (const [k, v] of Object.entries(storedSessionRefs)) { if (!(k in sessionRefDrafts.current)) sessionRefDrafts.current[k] = v }
    if (prevSlot.current) setDraft(drafts.current, prevSlot.current, inputRef.current)
    const stagedNow = stagedNowRef.current
    if (prevSlot.current) setFileDraft(fileDrafts.current, prevSlot.current, stagedNow.files)
    if (prevSlot.current) setPasteDraft(pasteDrafts.current, prevSlot.current, stagedNow.pastes)
    if (prevSlot.current) setSessionRefDraft(sessionRefDrafts.current, prevSlot.current, stagedNow.sessions)
    const prevSlotVal = prevSlot.current
    prevSlot.current = activeSlot
    // Create-carry (see createCarryRef): only on the transition the create itself
    // made, from the slot the snapshot was taken on. A switch the user made while
    // the create was pending keeps the create from activating at all, so it never
    // matches here and a plain switch restores drafts exactly as before.
    const activation = lastCreatedActivationRef.current
    const carry = activation && activation.slot === activeSlot ? createCarryRef.current.get(activation.requestId) : undefined
    // A consumed snapshot is spent. The others survive ordinary switches, so
    // leaving and returning to the origin while a create is pending keeps the
    // baseline the create started from. The map stays small: an entry is
    // added per create, and the oldest are dropped past a handful.
    if (carry && activation) createCarryRef.current.delete(activation.requestId)
    while (createCarryRef.current.size > 8) createCarryRef.current.delete(createCarryRef.current.keys().next().value as string)
    let carried: string | null = null
    // Carry only a text-only draft: nothing staged when the create started and
    // nothing staged now. A file or session ref staged at either end belongs
    // with the caption, so the whole draft stays in the old session instead.
    const nothingStaged = !!carry && carry.staged === NOTHING_STAGED && stagedIdentity(stagedNow.files, stagedNow.sessions) === NOTHING_STAGED
    if (carry && activeSlot && prevSlotVal === carry.origin && nothingStaged && carry.paneWrites === paneWrites()) {
      const typed = typedDuringCreate(carry.baseline, inputRef.current)
      if (typed !== null) {
        // A large paste in the window became a `[ Paste #N ]` token whose block
        // sits in the old slot's paste list. The token and its block move
        // together, renumbered against the new slot's own blocks, or the send
        // would carry the bare token and the content would belong to no draft.
        const blocks = stagedNow.pastes
        const moved = carryPastes(typed, pruneBlocksUtil(typed, blocks), pasteDrafts.current[activeSlot] ?? [])
        carried = moved.text
        setPasteDraft(pasteDrafts.current, activeSlot, moved.pastes)
        if (prevSlotVal) {
          setDraft(drafts.current, prevSlotVal, carry.baseline)
          setPasteDraft(pasteDrafts.current, prevSlotVal, pruneBlocksUtil(carry.baseline, blocks))
        }
        // The dictation record never moves to the new chat (see
        // dictationProvenance): it stays with a dictated draft from before
        // the create, and the origin is unmarked when its restored draft is
        // typed or empty.
        if (!carry.dictated || !carry.baseline.trim()) clearDictated(prevSlotVal)
      }
    }
    // A composer with no chat yet keeps no draft of its own: whatever it held is
    // gone once it shows a chat, unless the carry above moved it, so its
    // dictation record goes too.
    if (prevSlotVal === null && activeSlot !== null) clearDictated(null)
    const raw = safeGetSessionItem(PREFILL_STORAGE_KEY)
    const storedDraft = activeSlot ? drafts.current[activeSlot] ?? '' : ''
    const draftFallback = carried !== null ? appendTypedText(storedDraft, carried) : storedDraft
    // What this switch put in the composer, for the create-carry re-arm below.
    let restoredInput: string | null = null
    const restoreInput = (value: string) => { restoredInput = value; setInput(value) }
    // The prefill hint describes THIS composer's seeded text. A switch that
    // restores a plain draft drops it; the hint no longer expires on its own
    // clock, so without this it would follow the user to an unrelated session.
    let seeded = false
    if (raw) {
      try {
        const { slotKey, prompt, ts, external } = JSON.parse(raw)
        if (Date.now() - (ts ?? 0) > 30_000) { sessionStorage.removeItem(PREFILL_STORAGE_KEY); restoreInput(draftFallback) }
        else if (slotKey === activeSlot) {
          sessionStorage.removeItem(PREFILL_STORAGE_KEY)
          consumedPrefillRef.current = `${slotKey}:${ts}`
          if (external === true) markExternalPrefill(slotKey)
          // A launcher seed and text typed during its create are both the user's;
          // neither may overwrite the other.
          restoreInput(carried !== null ? appendTypedText(prompt, carried) : prompt)
          // Same hint the pendingInput and widget paths raise: it is what lifts the
          // composer from its ~6-line typing cap to the prefill cap. Without it a
          // hand-off's error report (13+ lines) sat in a 140px box showing only its
          // tail, and nothing on the page said the composer had been seeded at all.
          raisePrefillHint()
          seeded = true
        }
        else { restoreInput(draftFallback) }
      } catch { sessionStorage.removeItem(PREFILL_STORAGE_KEY); restoreInput(draftFallback) }
    } else if (prevSlotVal === activeSlot && !!activeSlot && consumedPrefillRef.current?.startsWith(`${activeSlot}:`)) {
      // (see the note below) -- the composer still holds the seed, so the hint
      // it arrived with stays too.
      seeded = true
      // StrictMode re-invoked this mount effect for the SAME active slot after
      // the first invoke already consumed+removed the prefill. The composer
      // already holds the staged prompt; a setInput(draftFallback) here would
      // wipe it back to the empty draft. Leave the composer as-is. (A genuine
      // slot switch changes activeSlot, so prevSlotVal !== activeSlot and this
      // branch cannot mask a real draft restore.)
    } else { restoreInput(draftFallback) }
    // The ?new=1 flow parks on a null slot while its create is in flight, so
    // the activation comes from no slot. Only that switch, onto no slot,
    // re-arms the snapshot against the composer it just restored; an ordinary
    // switch keeps the snapshot the create took.
    const pendingCreate = foregroundCreateIdRef.current
    if (!activeSlot && pendingCreate && !noCarryCreateIdsRef.current.has(pendingCreate)) {
      createCarryRef.current.set(pendingCreate, {
        origin: activeSlot,
        baseline: restoredInput ?? inputRef.current,
        // What this switch is about to stage, not what the outgoing slot had.
        staged: stagedIdentity(activeSlot ? fileDrafts.current[activeSlot] : undefined, activeSlot ? sessionRefDrafts.current[activeSlot] : undefined),
        dictated: isDictated(activeSlot), paneWrites: paneWrites(),
      })
    }
    if (!seeded) setPrefillHint(false)
    // Restore the incoming slot's staged file attachments (copy so the
    // live state array and the stored draft don't share a reference).
    setPendingFiles(activeSlot ? (fileDrafts.current[activeSlot] ?? []).slice() : [])
    // Staged folder references need no restore of their own: the chips derive
    // from `@rel/` tokens in the composer text, and the text draft restored
    // above is per-slot. A folder staged in slot A therefore reappears with
    // slot A's draft and never bleeds into slot B.
    // Restore the incoming slot's collapsed-paste blocks (deep copy so the live
    // state and the stored draft don't share references). Without this the
    // token text rehydrates from the text draft but its backing block is gone,
    // leaving a dead `[ Paste #N · M lines ]` literal in the input.
    setPasteBlocks(activeSlot
      ? (pasteDrafts.current[activeSlot] ?? []).map(b => ({ ...b }))
      : [])
    // Restore the incoming slot's staged session references (copy per record so
    // the live state and the stored draft never share a reference).
    setPendingSessions(activeSlot
      ? (sessionRefDrafts.current[activeSlot] ?? []).map(r => ({ ...r }))
      : [])
    knowledgeFetchRef.current.clearResults()
    const heldFailure = takeSlotUploadFailure(activeSlot)
    if (heldFailure || heldFailureRef.current.slot !== activeSlot) heldFailureRef.current = { slot: activeSlot, message: heldFailure }
    setUploadError(heldFailureRef.current.message)
    // Upload hints are kept per slot (useComposerStaging).
    // A pane-level action failure ("Fork failed", "Could not read …") belongs to
    // the slot it happened in; carried over, it reads as the new slot's.
    setActionError(prev => prev?.preserveOnSwitch ? prev : null)
    flushDrafts()
  }, [activeSlot, flushDrafts, raisePrefillHint, setInput, paneWrites,
    // Refs and state setters: stable, so the effect still runs on a slot change only.
    drafts, fileDrafts, pasteDrafts, sessionRefDrafts, pickedFileTokens, prevSlot, stagedNowRef, lastCreatedActivationRef, inputRef,
    consumedPrefillRef, foregroundCreateIdRef, setPendingFiles, setPasteBlocks, setPendingSessions, knowledgeFetchRef,
    setUploadError, setActionError, setPrefillHint])
  // A failure held while this page already shows its chat (a request an earlier
  // page instance started, settling after the person came back) reports at once.
  useEffect(() => onSlotUploadFailureHeld(slot => {
    if (slot !== activeSlot) return
    const message = takeSlotUploadFailure(slot)
    if (!message) return
    heldFailureRef.current = { slot, message }
    setUploadError(message)
  }), [activeSlot, setUploadError])
  // Persist drafts on unmount (navigating away from chat page)
  useEffect(() => () => {
    if (saveDraftsTimer.current) { clearTimeout(saveDraftsTimer.current); saveDraftsTimer.current = null }
    if (prevSlot.current) setDraft(drafts.current, prevSlot.current, inputRef.current)
    if (prevSlot.current) setFileDraft(fileDrafts.current, prevSlot.current, pendingFilesRef.current)
    if (prevSlot.current) setPasteDraft(pasteDrafts.current, prevSlot.current, pasteBlocksRef.current)
    if (prevSlot.current) setSessionRefDraft(sessionRefDrafts.current, prevSlot.current, pendingSessionsRef.current)
    flushDrafts()
  }, [flushDrafts, saveDraftsTimer, prevSlot, drafts, inputRef, fileDrafts, pendingFilesRef, pasteDrafts, pasteBlocksRef, sessionRefDrafts, pendingSessionsRef])
  // Flush pending draft save on tab close / refresh (debounce may not fire)
  useEffect(() => {
    const h = () => {
      if (prevSlot.current) setDraft(drafts.current, prevSlot.current, inputRef.current)
      if (prevSlot.current) setFileDraft(fileDrafts.current, prevSlot.current, pendingFilesRef.current)
      if (prevSlot.current) setPasteDraft(pasteDrafts.current, prevSlot.current, pasteBlocksRef.current)
      if (prevSlot.current) setSessionRefDraft(sessionRefDrafts.current, prevSlot.current, pendingSessionsRef.current)
      flushDrafts()
    }
    // pagehide too: a frame its host removes (a relayed pane evicted or
    // reconnected) gets no beforeunload, only pagehide.
    window.addEventListener('beforeunload', h)
    window.addEventListener('pagehide', h)
    return () => {
      window.removeEventListener('beforeunload', h)
      window.removeEventListener('pagehide', h)
    }
  }, [flushDrafts, prevSlot, drafts, inputRef, fileDrafts, pendingFilesRef, pasteDrafts, pasteBlocksRef, sessionRefDrafts, pendingSessionsRef])
  // Answers a retired question card hands back land in this composer or in that slot's stored draft.
  // Off screen it counts only once the text draft is stored: on a failed save the
  // in-memory draft is put back, so `keepInComposer` holds the text without a copy here.
  useEffect(() => registerMainComposer((slot, text, showingOnly, place) => {
    if (slot === composerSlotRef.current) {
      // The ref too, and stored at once: a page that is being reloaded renders no more.
      inputRef.current = joinDraft(place, inputRef.current, text)
      setInput(prev => joinDraft(place, prev, text))
      setDraft(drafts.current, slot, inputRef.current)
      persistDrafts(drafts.current)
    } else {
      if (showingOnly) return false
      const before = drafts.current[slot] ?? ''
      setDraft(drafts.current, slot, joinDraft(place, before, text))
      if (!persistDrafts(drafts.current)) { setDraft(drafts.current, slot, before); return false }
    }
    if (place === 'first') putFirst(slot, text)
    return true
  }), [composerSlotRef, inputRef, setInput, drafts, putFirst])
  return { reconcileFileChipsRef, onComposerDraftCommit, noCarryCreateIdsRef }
}

interface StagedDraftPersistenceOptions {
  activeSlot: string | null
  composerSlotRef: MutableRefObject<string | null>
  stores: ComposerDraftStores
  staging: ComposerStaging
}

/**
 * Live-persists each staged resource under the slot the composer belongs to,
 * then advances that key. Called after the slot-change restore in
 * `useComposerDraftLifecycle` and after everything else that stages: a change
 * batched with a switch is written against the OUTGOING slot first.
 */
export function useStagedDraftPersistence({ activeSlot, composerSlotRef, stores, staging }: StagedDraftPersistenceOptions) {
  const { fileDrafts, pasteDrafts, sessionRefDrafts, saveDraftsDebounced } = stores
  const { pendingFiles, pendingFilesRef, pasteBlocks, pasteBlocksRef, pendingSessions, pendingSessionsRef } = staging
  useEffect(() => {
    pendingFilesRef.current = pendingFiles
    // Key off composerSlotRef, not activeSlot (see the composerSlotRef note).
    const s = composerSlotRef.current
    if (s) {
      setFileDraft(fileDrafts.current, s, pendingFiles)
      saveDraftsDebounced()
    }
    // Draft key is composerSlotRef; the slot-change effect handles that
    // transition.
  }, [pendingFiles, saveDraftsDebounced, pendingFilesRef, composerSlotRef, fileDrafts])
  useEffect(() => {
    pasteBlocksRef.current = pasteBlocks
    // Live-persist the composer's blocks so a slot switch / refresh restores
    // them alongside the text draft (mirrors the pendingFiles effect above).
    // Key off composerSlotRef, not activeSlot (see the composerSlotRef note).
    const s = composerSlotRef.current
    if (s) {
      setPasteDraft(pasteDrafts.current, s, pasteBlocks)
      saveDraftsDebounced()
    }
    // draft key is composerSlotRef; slot-change effect handles that transition.
  }, [pasteBlocks, saveDraftsDebounced, pasteBlocksRef, composerSlotRef, pasteDrafts])
  useEffect(() => {
    pendingSessionsRef.current = pendingSessions
    // Key off composerSlotRef, not activeSlot (see the composerSlotRef note).
    const s = composerSlotRef.current
    if (s) {
      setSessionRefDraft(sessionRefDrafts.current, s, pendingSessions)
      saveDraftsDebounced()
    }
    // draft key is composerSlotRef; slot-change effect handles that transition.
  }, [pendingSessions, saveDraftsDebounced, pendingSessionsRef, composerSlotRef, sessionRefDrafts])
  // Advance the composer draft key AFTER the three persist effects above. React
  // runs effects in declaration order, so on a slot switch each persist effect
  // has already written its changed value against the OUTGOING slot before this
  // repoints the key at the incoming one. Declared last on purpose. Moving it
  // earlier (or back into the slot-change effect) would let a file/paste change
  // batched with the switch smear onto the new slot.
  useEffect(() => { composerSlotRef.current = activeSlot }, [activeSlot, composerSlotRef])
}
