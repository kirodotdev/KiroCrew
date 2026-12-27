/**
 * Per-file inline comment draft persistence. Pending (unsubmitted) comments
 * survive `MarkdownPanel` close, page refresh, and browser crashes via
 * localStorage. Thin instance of `createSlotDraftStore`; keyed by
 * filePath, capped at COMMENT_DRAFT_MAX_FILES, no TTL. Uses `evictAfterWrite` so
 * a failed persist (e.g. QuotaExceeded) never silently drops in-memory drafts.
 */
import type { InlineComment, InlineCommentImage } from '../components/CommentOverlay'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { createSlotDraftStore } from './slotDraftStore'
import { safeRemoveItem, safeSetItem } from './safeStorage'
import { registerDraftKey } from '../lib/paneDraftMirror'

export const COMMENT_DRAFTS_KEY = 'mc-comment-drafts'
/** Cap stored files to prevent unbounded growth from long-term reviewers. */
export const COMMENT_DRAFT_MAX_FILES = 20

/** Accept only non-empty arrays of comments carrying the required string keys;
 *  return a deep copy isolating the store from caller mutations, or null to
 *  drop. Every InlineComment field is a primitive except `image`, which is
 *  copied on its own; adding another nested field would silently make this a
 *  shallow copy (no compile error) and must copy that field too. A malformed
 *  `image` drops the batch like any other malformed comment, because a box
 *  that is not inside its image cannot be drawn or reported. */
function isValidImage(v: unknown): boolean {
  if (v === undefined) return true
  if (!v || typeof v !== 'object') return false
  const img = v as InlineCommentImage
  const inUnit = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1
  // A box has area and ends inside the image. The slack absorbs float noise
  // from a box drawn to the image's far edge (0.7 + 0.3 = 1.0000000000000002).
  const boxOk = inUnit(img.x) && inUnit(img.y) && inUnit(img.w) && inUnit(img.h)
    && img.w > 0 && img.h > 0 && img.x + img.w <= 1 + 1e-9 && img.y + img.h <= 1 + 1e-9
  // Which use of the file the box is on: both or neither, and the use exists.
  const count = (n: unknown): n is number => typeof n === 'number' && Number.isInteger(n) && n >= 0
  const useOk = (img.nth === undefined && img.uses === undefined)
    || (count(img.nth) && count(img.uses) && img.nth < img.uses)
  return typeof img.src === 'string' && (img.path === undefined || typeof img.path === 'string') && boxOk && useOk
}

function isValidComments(v: unknown): InlineComment[] | null {
  if (!Array.isArray(v) || v.length === 0) return null
  const ok = v.every(c => c && typeof c === 'object'
    && typeof (c as InlineComment).id === 'string'
    && typeof (c as InlineComment).anchor === 'string'
    && typeof (c as InlineComment).text === 'string'
    && isValidImage((c as InlineComment).image))
  return ok
    ? v.map(c => {
      const copy = { ...(c as InlineComment) }
      if (copy.image) copy.image = { ...copy.image }
      return copy
    })
    : null
}

const store = createSlotDraftStore<InlineComment[]>({
  key: COMMENT_DRAFTS_KEY,
  storage: 'local',
  maxEntries: COMMENT_DRAFT_MAX_FILES,
  evictAfterWrite: true,
  sanitize: isValidComments,
})

export const loadCommentDrafts = store.load
export const saveCommentDrafts = store.save
/** Set (or delete if empty) the comments for a file path. */
export const setCommentsForFile = store.set
/** The entries whose pending comments the last write for them could not
 *  store (localStorage full), so they live only in the panel holding them and
 *  closing it loses them. Module-wide like the store: every panel on an entry
 *  writes through here. */
const unsavedEntries = new Set<string>()

/** While any entry holds comments only in memory, a reload or a closed
 *  browser tab loses them, so the document asks before it unloads, as
 *  `usePanelTabs` does for unsaved file edits. */
const warnUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
let unloadArmed = false
function syncUnloadGuard(): void {
  if (typeof window === 'undefined') return
  const armed = unsavedEntries.size > 0
  if (armed === unloadArmed) return
  unloadArmed = armed
  if (armed) window.addEventListener('beforeunload', warnUnload)
  else window.removeEventListener('beforeunload', warnUnload)
}
/** Entries the file cap evicted, with the ids their stored list held then,
 *  kept in storage so every browser tab sees them. A file missing from storage
 *  was either evicted or emptied by another copy (an empty list deletes the
 *  entry); only an evicted one still owes storage the comments a panel left as
 *  they were, and only those the evicted list still held. Ids only, so the
 *  record stays small next to the drafts it stands in for. */
const EVICTED_KEY = 'mc-comment-drafts-evicted'
const EVICTED_MAX_FILES = 50
registerDraftKey('local', EVICTED_KEY)

function loadEvicted(): Record<string, string[]> {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(EVICTED_KEY) ?? '{}')
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
    const evicted: Record<string, string[]> = {}
    for (const [k, v] of Object.entries(raw)) {
      if (Array.isArray(v) && v.every(id => typeof id === 'string')) evicted[k] = v
    }
    return evicted
  } catch { return {} }
}

function saveEvicted(evicted: Record<string, string[]>): void {
  // shortcut: past EVICTED_MAX_FILES the oldest records go, and a copy still
  // open on such a file reads its absence as removal; key records by holder
  // if that many evicted files with open panels shows up.
  const keys = Object.keys(evicted)
  for (const k of keys.slice(0, Math.max(0, keys.length - EVICTED_MAX_FILES))) delete evicted[k]
  // shortcut: a record write refused even after the reclaim retry is dropped,
  // and a later save to that evicted file reads its absence as removal; the
  // eviction that prompted it has just freed far more than the record needs.
  if (Object.keys(evicted).length === 0) safeRemoveItem(EVICTED_KEY)
  else safeSetItem(EVICTED_KEY, JSON.stringify(evicted))
}

/** Save `drafts`; once the write sticks, record what the cap evicted, and
 *  take off `filePath`'s record the ids this write settled (now stored, or
 *  removed by the caller). The rest stay owed to another copy that still
 *  holds them unchanged. */
function saveNoting(drafts: Record<string, InlineComment[]>, filePath: string, settled: Iterable<string>): boolean {
  const idsBefore = Object.entries(drafts).map(([k, v]) => [k, v.map(c => c.id)] as const)
  const ok = store.save(drafts)
  if (!ok) return false
  const evicted = loadEvicted()
  let changed = false
  if (evicted[filePath]) {
    const done = new Set(settled)
    const owed = evicted[filePath].filter(id => !done.has(id))
    if (owed.length !== evicted[filePath].length) changed = true
    if (owed.length) evicted[filePath] = owed
    else delete evicted[filePath]
  }
  for (const [k, ids] of idsBefore) {
    if (k in drafts) continue
    // A file evicted again still owes what its earlier eviction left unsettled.
    const owed = [...new Set([...(evicted[k] ?? []), ...ids])]
    delete evicted[k]
    evicted[k] = owed
    changed = true
  }
  if (changed) saveEvicted(evicted)
  return true
}

registerModuleStateReset(() => { unsavedEntries.clear(); syncUnloadGuard() })

const commentKey = (c: InlineComment) => JSON.stringify(c)

/** Record whether `filePath` now holds comments only in memory: one of
 *  `mine` (the caller's list) that storage (`nowStored`) does not hold as it
 *  is, and that was not in the list this copy last stored (`stored before`),
 *  which would mean another copy removed or sent it. */
function noteSave(filePath: string, ok: boolean, mine: InlineComment[], nowStored: InlineComment[] | undefined, storedBefore: InlineComment[]): boolean {
  const held = new Set((nowStored ?? []).map(commentKey))
  const known = new Set(storedBefore.map(commentKey))
  if (mine.some(c => !held.has(commentKey(c)) && !known.has(commentKey(c)))) unsavedEntries.add(filePath)
  else unsavedEntries.delete(filePath)
  syncUnloadGuard()
  return ok
}

/** Whether the pending comments under `filePath` could not be saved, so a
 *  close would lose them and has to ask first. */
export function commentsSaveFailed(filePath: string): boolean {
  return unsavedEntries.has(filePath)
}

/** The user chose to discard what could not be saved under `filePath`: a
 *  later close (the pop-out window's own, after the panel's) need not ask
 *  again. */
export function forgetCommentsSaveFailure(filePath: string): void {
  unsavedEntries.delete(filePath)
  syncUnloadGuard()
}

const sameComment = (a: InlineComment, b: InlineComment) => commentKey(a) === commentKey(b)

/** Per caller copy (`local`) and file: the list that copy last stored. It is
 *  the baseline the merge compares against, kept apart from `local` because
 *  `local` also holds what a refused write left only in memory. A file's
 *  baseline starts as the copy's own entry the first time it is saved. */
const storedBaselines = new WeakMap<object, Map<string, InlineComment[]>>()

function baselinesOf(local: Record<string, InlineComment[]>, filePath: string): Map<string, InlineComment[]> {
  let bases = storedBaselines.get(local)
  if (!bases) { bases = new Map(); storedBaselines.set(local, bases) }
  if (!bases.has(filePath)) bases.set(filePath, local[filePath] ?? [])
  return bases
}

/** Save one file's comments without touching any other file in storage, and
 *  merge them into what storage holds for that file by comment id.
 *  Several panels can hold their own copy of one entry (two browser tabs on
 *  the same file), so replacing the stored list from the caller's would drop
 *  what another copy saved since this one loaded. Against the list this
 *  caller last stored:
 *  - a comment the caller added or changed is saved as the caller has it;
 *  - one it left as it was keeps the stored version (another copy's edit),
 *    and stays out when storage no longer has it (another copy removed or
 *    sent it), unless the file cap evicted the entry while it held it and no
 *    copy has since stored or removed it;
 *  - one it removed is removed;
 *  - one stored that the caller never had (another copy added it) is kept.
 *  `local` gets the caller's own list and keeps every entry a failed write
 *  left only in memory; a refused write leaves the baseline where it was, so
 *  what it carried still counts as the caller's own on the next save.
 *  Returns whether the write stuck; `commentsSaveFailed` reads it per entry. */
export function persistFileComments(local: Record<string, InlineComment[]>, filePath: string, comments: InlineComment[]): boolean {
  const bases = baselinesOf(local, filePath)
  const storedBefore = bases.get(filePath) ?? []
  const baseline = new Map(storedBefore.map(c => [c.id, c]))
  store.set(local, filePath, comments)
  const fresh = store.load()
  const before = fresh[filePath]
  const stored = new Map((before ?? []).map(c => [c.id, c]))
  const evicted = new Set(loadEvicted()[filePath] ?? [])
  const mine = new Set(comments.map(c => c.id))
  const merged: InlineComment[] = []
  for (const c of comments) {
    const was = baseline.get(c.id)
    const theirs = stored.get(c.id)
    if (!was || !sameComment(was, c)) merged.push(c)
    else if (theirs) merged.push(theirs)
    else if (evicted.has(c.id)) merged.push(c)
  }
  for (const [id, c] of stored) if (!mine.has(id) && !baseline.has(id)) merged.push(c)
  store.set(fresh, filePath, merged)
  const removed = storedBefore.map(c => c.id).filter(id => !mine.has(id))
  const ok = saveNoting(fresh, filePath, [...merged.map(c => c.id), ...removed])
  if (ok) bases.set(filePath, comments)
  return noteSave(filePath, ok, comments, ok ? merged : before, storedBefore)
}

/** Remove delivered comments for `filePath` from both storage and the
 *  caller's copy, each filtered on its own. Storage may hold a newer version
 *  of the file (another panel instance reopened it and saved edits), so it is
 *  filtered as stored rather than overwritten from `local`; `local` keeps any
 *  entry a failed write left only in memory. When storage has no entry for the
 *  file, the filtered local entry is saved. Returns whether the write stuck. */
export function dropDeliveredComments(local: Record<string, InlineComment[]>, filePath: string, delivered: (c: InlineComment) => boolean): boolean {
  const bases = baselinesOf(local, filePath)
  const storedBefore = bases.get(filePath) ?? []
  const sent = (local[filePath] ?? []).filter(delivered).map(c => c.id)
  const mine = (local[filePath] ?? []).filter(c => !delivered(c))
  store.set(local, filePath, mine)
  const fresh = store.load()
  const stored = fresh[filePath]
  const left = stored ? stored.filter(c => !delivered(c)) : mine
  store.set(fresh, filePath, left)
  const ok = saveNoting(fresh, filePath, [...left.map(c => c.id), ...sent])
  if (ok) {
    // What this copy now has stored: its comments storage holds as they are,
    // and the ones it had stored before (gone now only if another copy
    // removed them). A comment a refused write left in memory stays out, so
    // the next save still writes it.
    const held = new Set(left.map(commentKey))
    const known = new Set(storedBefore.map(commentKey))
    bases.set(filePath, mine.filter(c => held.has(commentKey(c)) || known.has(commentKey(c))))
  }
  return noteSave(filePath, ok, mine, ok ? left : stored, storedBefore)
}
