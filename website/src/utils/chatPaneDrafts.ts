/**
 * Per-slot composer drafts for ChatPane — the pane's instance of the repo's
 * slot-draft store (`createSlotDraftStore`), alongside `chatDrafts` (ChatPage
 * text) and `chatFileDrafts` (ChatPage attachments).
 *
 * Why a separate KEY rather than ChatPage's stores: ChatPage holds its draft
 * maps in memory and persists them wholesale on its own schedule, so a second
 * writer on the same key would be overwritten by ChatPage's next save (and
 * ChatPage would never see the pane's write until a reload). The pane instead
 * does read-modify-write against its own key on every access, so several
 * panes — split view — can share it safely.
 *
 * What it holds: the composer of every slot a pane is NOT currently showing.
 * A pane can be rebound to another slot without remounting (the Members page
 * switches `slotKey` on one instance), and a send's recovery can land after
 * that switch; both park here. The on-screen slot's composer is the live
 * React state — the store is authoritative only for off-screen slots, which
 * is why the pane writes on rebind and unmount rather than per keystroke.
 *
 * A parked draft is ONE value: text, attachment paths and the collapsed paste
 * blocks behind any `[ Paste #N · M lines ]` token in that text, stored
 * together under one key so they are written, evicted and read as a unit. The
 * token is meaningless without its block — text restored without blocks would
 * show a chip that expands to nothing and send the literal token string — so
 * no eviction, quota refusal or corruption can separate the two: a slot's
 * draft is either whole or gone. Blocks therefore have exactly the text's
 * lifetime here — never longer (no localStorage copy outliving the tab, unlike
 * the main chat's `chatPasteDrafts`, whose text draft DOES survive a reload).
 *
 * Storage: sessionStorage, with a small byte cap. The pane's parking is a
 * within-session hand-off (a rebind, a page change), so it does not need to
 * outlive the tab; keeping it out of localStorage means ChatPage's two 2 MiB
 * stores can never crowd a parked pane draft out of a shared quota (so a
 * draft a Split View page lent its pane parks here when the page could not
 * store it as the pane hands it back, naming the saved text it supersedes). Every
 * entry is ALSO mirrored in memory: reads prefer the mirror (write-through,
 * so within this tab it is the latest write even when storage refused it) and
 * fall back to storage, which is what a reloaded tab has.
 */
import { readMessageQuote, type MessageQuote } from '../chat-core/composer/messageQuote'
import { createSlotDraftStore } from './slotDraftStore'
import { DRAFT_MAX_ENTRIES } from './draftConstants'
import { sanitizePasteBlocks } from './chatPasteDrafts'
import { carryPastes, mergeCarriedDraft, type PasteBlock } from './pasteTokens'
import { mergeReplyIntoDraft } from './chatDrafts'
import { registerModuleStateReset } from '../lib/moduleStateReset'

export const PANE_DRAFTS_KEY = 'mc-pane-drafts'
/** The key attachment paths were parked under while text and paths were two
 *  stores; read once to fold its entries into the unified draft, then removed. */
export const LEGACY_PANE_FILE_DRAFTS_KEY = 'mc-pane-file-drafts'
/** Byte budget for parked pane drafts — a fraction of ChatPage's 2 MiB: parked
 *  drafts are a hand-off, not an archive, and the in-memory mirror covers the
 *  eviction / persist-failure cases for the live session. A paste block IS the
 *  text its token stands in for, so a parked paste costs what the same paste
 *  typed out would; the oldest slots are evicted whole until the blob fits. */
export const PANE_DRAFTS_MAX_BYTES = 256 * 1024

export interface PaneDraft {
  text: string
  files: string[]
  /** Blocks behind the `[ Paste #N · M lines ]` tokens in `text`. */
  pastes: PasteBlock[]
  /** The whole message quoted into the next send (`useMessageQuote`), as its card and not in `text`. */
  quote?: MessageQuote
  /** Recovered sends already in `text`: stored in the same entry so they cannot part from it, and
   *  in a `PaneDraftHost.keep`, the records to retire once a saved copy holds the text. */
  applied?: string[]
  /** On a park of a draft a Split View page's stores refused (and on a pane's park of it):
   *  `textPrint` of the page's saved text this draft is newer than. */
  over?: string
}

/** A short fixed-length print of a saved text (32-bit FNV-1a). Only the text: a reloaded page's
 *  restore prunes its paste blocks and unstages its files, but never rewrites it. */
export function textPrint(s: string): string {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 0x01000193)
  return (h >>> 0).toString(16).padStart(8, '0')
}

/** The page a Split View pane sits in (ChatPage), which keeps the saved copy
 *  of a chat's unsent draft while the pane shows it. `lend` hands the pane the
 *  page's draft of a chat (null: the page keeps it, and the pane runs on its
 *  own store as anywhere else); `keep` writes the pane's draft back as the
 *  page's, ending the loan when `done`, and says whether a saved copy holds it
 *  (`stored`: the page's, or this store's for a `done` keep while the page
 *  unmounts; then the records of its `applied` sends retire). A `park` keep
 *  (`done`, or a pane's at pagehide) the page's stores refused parks the draft
 *  in this store as well, so a reload keeps it, with `over`; `ownsPark` says,
 *  while the page lives, whether a park a pane took is that one (`older`: the
 *  pane leaves it for the page's newer copy, which `lend` brings) or grew at its
 *  end from it while the page still holds what it parked (`newer`: the pane
 *  shows the park, and the lend adds only its files). When
 *  the page gained something on its own since the last keep, `shown` is the
 *  pane's draft with it merged in, for the pane to show; otherwise null, and
 *  null too while a link's or a widget's text is in the page (that gain is saved, not shown).
 *  `drop` empties the page's copy while it still trims to `text` (a command
 *  that ran after the pane handed its draft back), and says whether it did.
 *  A staged quote is not handed back: the page has no place for it yet, so the pane parks it in this store.
 *  `restore` adds a payload handed back after the pane handed its draft back
 *  (a refused send) to the page's copy, and is true once a saved copy holds it
 *  (then its `applied` sends' records retire); false leaves it to this store. */
export interface PaneDraftHost {
  lend: (slot: string) => PaneDraft | null
  keep: (slot: string, draft: PaneDraft, done?: boolean, park?: boolean) => { shown: PaneDraft | null; stored: boolean }
  drop: (slot: string, text: string) => boolean
  ownsPark: (slot: string, parked: PaneDraft) => 'older' | 'newer' | null
  restore: (slot: string, draft: PaneDraft) => boolean
}

const holds = (d: PaneDraft) => !!(d.text || d.files.length || d.pastes.length || d.quote)

/** Corruption guard, emptiness predicate and defensive copier for one parked
 *  draft. Anything that is not an object with a string `text` is dropped; a
 *  non-array `files` / `pastes` reads as none; an invalid block is dropped by
 *  the shared block sanitizer. A draft with nothing in it is `null`, which the
 *  store treats as "delete the slot". */
function sanitizeDraft(v: unknown): PaneDraft | null {
  if (!v || typeof v !== 'object') return null
  const d = v as Record<string, unknown>
  if (typeof d.text !== 'string') return null
  const files = Array.isArray(d.files) ? d.files.filter((x): x is string => typeof x === 'string') : []
  const pastes = sanitizePasteBlocks(d.pastes) ?? []
  // A quote alone is a draft and counts in the byte budget as typed text does: it is as unsent as
  // text, and at most 1,500 characters. Over the budget the oldest slot goes whole, as for any draft.
  const quote = readMessageQuote(d)
  if (!d.text && !files.length && !pastes.length && !quote) return null
  const applied = d.text && Array.isArray(d.applied) ? d.applied.filter((x): x is string => typeof x === 'string' && !!x) : []
  return { text: d.text, files, pastes, ...(quote ? { quote } : {}), ...(applied.length ? { applied } : {}), ...(typeof d.over === 'string' && d.over ? { over: d.over } : {}) }
}

const store = createSlotDraftStore<PaneDraft>({
  key: PANE_DRAFTS_KEY,
  storage: 'session',
  maxEntries: DRAFT_MAX_ENTRIES,
  maxStoreBytes: PANE_DRAFTS_MAX_BYTES,
  sanitize: sanitizeDraft,
})

const EMPTY: PaneDraft = { text: '', files: [], pastes: [] }

/** Fold drafts parked by the two-store layout — a bare text string per slot
 *  under PANE_DRAFTS_KEY, a path list per slot under the legacy file key —
 *  into the unified shape. sessionStorage outlives a reload of the same tab,
 *  so a tab that parked a draft, then reloaded into this code, must still get
 *  it back rather than find the sanitizer dropping the string. Runs once per
 *  module load, before the first read; a slot that already has a unified
 *  entry keeps it. Folded drafts also go into the mirror, so this tab hands
 *  them back even if the unified write is refused.
 *
 *  The fold is DONE only once the unified blob is on disk: `legacyFolded`
 *  latches, and the legacy path key is removed, only after the write is seen
 *  to have stuck. A refused write leaves both legacy blobs untouched and the
 *  latch open, so the next access folds again instead of a later park
 *  overwriting the still-legacy text blob with a unified one that never held
 *  those drafts. */
let legacyFolded = false
/** Slots this tab has written since load. A fold that runs (or re-runs, after
 *  a refused write) must not put a legacy copy back under a slot the tab has
 *  since parked over or consumed with `takePaneDraft` — the legacy blob can
 *  outlive that write only while the unified one keeps being refused. */
const writtenSinceLoad = new Set<string>()

/** A stored `Record<slot, value>` blob, or `{}` when absent or unreadable. */
function parseSlotMap(raw: string | null): Record<string, unknown> {
  if (!raw) return {}
  try {
    const parsed: unknown = JSON.parse(raw)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Record<string, unknown> : {}
  } catch { return {} }
}

function foldLegacyDrafts(): void {
  if (legacyFolded) return
  try {
    const rawTexts = sessionStorage.getItem(PANE_DRAFTS_KEY)
    const rawFiles = sessionStorage.getItem(LEGACY_PANE_FILE_DRAFTS_KEY)
    if (!rawTexts && !rawFiles) { legacyFolded = true; return }
    // Each blob parses on its own: a malformed path blob must not cost the
    // text drafts beside it (or the other way round) — only the unreadable
    // one reads as empty.
    const texts = parseSlotMap(rawTexts)
    const files = parseSlotMap(rawFiles)
    // Nothing legacy on disk (the text blob is already unified, no path blob):
    // there is nothing to fold and nothing to retire.
    if (rawFiles === null && !Object.values(texts).some((v) => typeof v === 'string')) { legacyFolded = true; return }
    const drafts = store.load()
    const slots = new Set([...Object.keys(texts), ...Object.keys(files)])
    for (const slot of slots) {
      if (slot in drafts || writtenSinceLoad.has(slot)) continue
      const text = typeof texts[slot] === 'string' ? texts[slot] as string : ''
      const paths = Array.isArray(files[slot]) ? (files[slot] as unknown[]).filter((x): x is string => typeof x === 'string') : []
      if (!text && !paths.length) continue
      const draft: PaneDraft = { text, files: paths, pastes: [] }
      store.set(drafts, slot, draft)
      if (!mirror.has(slot)) mirror.set(slot, copy(draft))
    }
    // This tab's parked drafts ride along (a slot parked over its legacy copy,
    // or refused earlier), so the blob that replaces the legacy one is whole.
    carryTabState(drafts)
    // Written even when nothing was folded (every legacy slot already parked
    // over or taken): the legacy blobs are retired ONLY by a unified write
    // that is seen to stick, never by the fold deciding it has nothing to add.
    store.save(drafts)
    // `save` caps `drafts` in place and writes exactly its serialization, so
    // the write stuck iff the blob on disk is that serialization. A slot the
    // cap evicted is gone from both — that is the byte budget, not a failure —
    // and this tab still has it from the mirror. Only a stuck write closes the
    // fold; a refused one leaves the legacy blobs as the copy on disk.
    const stuck = sessionStorage.getItem(PANE_DRAFTS_KEY) === JSON.stringify(drafts)
    if (!stuck) return
    legacyFolded = true
    if (rawFiles) sessionStorage.removeItem(LEGACY_PANE_FILE_DRAFTS_KEY)
  } catch { legacyFolded = true /* unreadable legacy blob: nothing to fold */ }
}

/** In-memory mirror of every parked draft: the fallback when storage refused
 *  the write (quota, disabled) or evicted the entry. Lives as long as the tab. */
const mirror = new Map<string, PaneDraft>()

/** Make `drafts` (a freshly loaded store map about to be saved) agree with
 *  this tab's own state before the write: every mirrored draft OVERWRITES the
 *  stored one — a write storage refused earlier may have left a stale entry
 *  on disk, and the mirror is the newer truth — and every slot the tab has
 *  cleared since load is deleted, so a stale entry does not come back on
 *  reload as if the recovery or the take never happened. */
function carryTabState(drafts: Record<string, PaneDraft>): void {
  for (const [s, d] of mirror) store.set(drafts, s, d)
  for (const s of writtenSinceLoad) if (!mirror.has(s)) delete drafts[s]
}

function copy(d: PaneDraft): PaneDraft {
  return { text: d.text, files: d.files.slice(), pastes: d.pastes.slice(), ...(d.quote ? { quote: d.quote } : {}), ...(d.text && d.applied?.length ? { applied: d.applied.slice() } : {}), ...(d.over ? { over: d.over } : {}) }
}

/** The parked composer for `slot`, or empty. The mirror first — it is
 *  write-through, so within this tab it is always the latest write even when
 *  storage refused it — then storage, which is what a reloaded tab has. */
export function readPaneDraft(slot: string): PaneDraft {
  foldLegacyDrafts()
  const m = mirror.get(slot)
  if (m) return copy(m)
  return copy(store.load()[slot] ?? EMPTY)
}

/** Read AND clear `slot`'s parked composer — for a pane that is about to show
 *  it live. Once live, the composer is the single copy; leaving the store's
 *  entry in place would let a later park overwrite what arrived in between. */
export function takePaneDraft(slot: string): PaneDraft {
  const draft = readPaneDraft(slot)
  if (holds(draft)) writePaneDraft(slot, EMPTY)
  return draft
}

/** Park `slot`'s composer verbatim, as one unit. An empty draft deletes the
 *  entry. True when storage took the write, not only the in-memory mirror. */
export function writePaneDraft(slot: string, draft: PaneDraft): boolean {
  // Fold FIRST: the fold may put a legacy copy of this very slot into the
  // mirror, and this write — a park or a take's clear — must be the last word.
  foldLegacyDrafts()
  writtenSinceLoad.add(slot)
  // Delete-then-set: the mirror's insertion order is the recency the store's
  // byte cap evicts by (carryTabState replays it oldest-first), so a slot
  // written again must move to the newest position, not keep its old one and
  // be the first casualty of the next over-budget park.
  mirror.delete(slot)
  if (holds(draft)) mirror.set(slot, copy(draft))
  const drafts = store.load()
  carryTabState(drafts)
  store.set(drafts, slot, draft)
  return store.save(drafts)
}

/** Panes currently SHOWING a slot, so a late arrival for that slot can be
 *  handed to the live composer instead of sitting in the store until a park
 *  from that very pane overwrites it. Module-level: the arrival comes from a
 *  closure of a pane instance that may be long gone (unmounted, remounted). */
const listeners = new Map<string, Set<() => void>>()

/** Be told when something merges into `slot`'s parked draft while the caller
 *  shows that slot. The callback should `takePaneDraft` and merge. */
export function subscribePaneDraft(slot: string, onArrival: () => void): () => void {
  let subs = listeners.get(slot)
  if (!subs) { subs = new Set(); listeners.set(slot, subs) }
  subs.add(onArrival)
  return () => {
    subs!.delete(onArrival)
    if (subs!.size === 0) listeners.delete(slot)
  }
}

/** Whether some pane is showing `slot` right now. */
export function hasPaneListener(slot: string): boolean {
  return (listeners.get(slot)?.size ?? 0) > 0
}

/** Merge a late recovery (or a late upload) into `slot`'s parked composer:
 *  text appends under the shared recovery rule, paths union, paste blocks
 *  carry over with their tokens re-numbered past the parked ones
 *  (`carryPastes`). Any pane showing the slot is notified so it can take the
 *  merge into its live composer. True when storage took the write. */
export function mergePaneDraft(slot: string, text: string, files: string[], pastes: PasteBlock[] = [], recoveredIds: readonly string[] = []): boolean {
  const cur = readPaneDraft(slot)
  const carried = carryPastes(text, pastes, cur.pastes)
  const applied = [...new Set([...(cur.applied ?? []), ...(text ? recoveredIds : [])])]
  const stored = writePaneDraft(slot, {
    text: text ? mergeCarriedDraft(cur.text, carried) : cur.text,
    files: [...cur.files, ...files.filter((f) => !cur.files.includes(f))],
    pastes: carried.pastes,
    quote: cur.quote,
    applied,
    // A late arrival does not change which saved copy the park supersedes.
    ...(cur.over ? { over: cur.over } : {}),
  })
  const subs = listeners.get(slot)
  if (subs) for (const fn of Array.from(subs)) fn()
  return stored
}

/** Text a live composer should SWAP OUT for the next arrival on its slot,
 *  instead of appending to it. Set by `swapPaneDraftText`, taken once by the
 *  pane's arrival handler (`takePaneDraftSwap`). */
const swaps = new Map<string, string>()

/** The suggested prompt last put into each slot's composer, for `suggestPaneDraft`. */
const lastSuggested = new Map<string, string>()

/** Put a suggested prompt into `slot`'s composer IN PLACE OF the one this
 *  put there last, but only while the composer still holds exactly that one
 *  (nothing typed or edited since): a second prompt then replaces the first
 *  instead of stacking on it. When the composer holds anything else the text
 *  appends under the shared merge rule, so nothing the user wrote is dropped. */
export function suggestPaneDraft(slot: string, next: string): void {
  const p = lastSuggested.get(slot)?.trim()
  lastSuggested.set(slot, next)
  if (!p) { mergePaneDraft(slot, next, []); return }
  if (hasPaneListener(slot)) {
    // Live composer: the parked store is empty (the pane took it), so the
    // swap is decided against the composer's own text in its arrival handler.
    swaps.set(slot, p)
    mergePaneDraft(slot, next, [])
    return
  }
  const cur = readPaneDraft(slot)
  if (cur.text.trim() === p) { writePaneDraft(slot, { ...cur, text: next }); return }
  mergePaneDraft(slot, next, [])
}

/** The reply a dashboard page last added to each slot's composer, for `appendPaneDraftReply`. */
const replies = new Map<string, string>()

/** Add a dashboard page's reply to `slot`'s composer under `mergeReplyIntoDraft`:
 *  appended after what is there, unless already present as a paragraph. Unlike
 *  `suggestPaneDraft` it never replaces, so replies to two cards both stay. */
export function appendPaneDraftReply(slot: string, text: string): void {
  if (hasPaneListener(slot)) {
    // Live composer: the parked store is empty (the pane took it), so the
    // duplicate check runs against the composer's own text in its arrival handler.
    replies.set(slot, text)
    mergePaneDraft(slot, text, [])
    return
  }
  const cur = readPaneDraft(slot)
  if (mergeReplyIntoDraft(cur.text, text) === cur.text) return
  mergePaneDraft(slot, text, [])
}

/** Read AND clear the pending dashboard reply for `slot` (see `appendPaneDraftReply`). */
export function takePaneDraftReply(slot: string): string | undefined {
  const r = replies.get(slot)
  replies.delete(slot)
  return r
}

/** Read AND clear the pending swap for `slot` (see `swapPaneDraftText`). */
export function takePaneDraftSwap(slot: string): string | undefined {
  const s = swaps.get(slot)
  swaps.delete(slot)
  return s
}

/** Test-only: drop the in-memory mirror and every subscriber. The mirror is
 *  read BEFORE storage by design, so `sessionStorage.clear()` between tests
 *  does not reset it — a pane unmounted at the end of one test parks its
 *  composer here and the next test's rebind to that slot would take it. */
export function __resetPaneDraftsForTests(): void {
  mirror.clear()
  listeners.clear()
  swaps.clear()
  replies.clear()
  lastSuggested.clear()
  // The store is the fallback read when the mirror is empty, so a reset that
  // left the persisted entries behind would hand the previous test's park
  // straight back on the next mount. Best-effort: a suite that stubs storage
  // to throw is exercising exactly that refusal.
  try {
    sessionStorage.removeItem(PANE_DRAFTS_KEY)
    sessionStorage.removeItem(LEGACY_PANE_FILE_DRAFTS_KEY)
  } catch { /* storage unavailable or stubbed to refuse */ }
  legacyFolded = false
  writtenSinceLoad.clear()
}
registerModuleStateReset(__resetPaneDraftsForTests)
