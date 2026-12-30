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
/** Entries the file cap evicted, with the comments their stored list held
 *  then, by id. The shared ids record keeps its small, backwards-compatible
 *  shape; snapshots live separately so an older tab can still settle ids. A
 *  missing snapshot falls back to the caller's copy. */
type EvictedComments = Record<string, InlineComment | null>
const EVICTED_KEY = 'mc-comment-drafts-evicted'
const EVICTED_TEXT_KEY = 'mc-comment-drafts-evicted-text'
const EVICTED_MAX_FILES = 50
registerDraftKey('local', EVICTED_KEY)

function storedObject(key: string): Record<string, unknown> {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(key) ?? '{}')
    return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as Record<string, unknown> : {}
  } catch { return {} }
}

function loadEvicted(): Record<string, EvictedComments> {
  const ids = storedObject(EVICTED_KEY)
  const text = storedObject(EVICTED_TEXT_KEY)
  const evicted: Record<string, EvictedComments> = {}
  for (const [filePath, value] of Object.entries(ids)) {
    if (!Array.isArray(value) || !value.every(id => typeof id === 'string')) continue
    const snapshots = text[filePath]
    const byId = snapshots && typeof snapshots === 'object' && !Array.isArray(snapshots)
      ? snapshots as Record<string, unknown>
      : {}
    evicted[filePath] = Object.fromEntries(value.map(id => {
      const comment = isValidComments([byId[id]])?.[0]
      return [id, comment ?? null]
    }))
  }
  return evicted
}

/** The ids are written first; when storage refuses them, the text is given
 *  up to make room. `added` names, per file, the snapshots this save put in:
 *  a refused text write retries without them and keeps the earlier ones. */
function saveEvicted(evicted: Record<string, EvictedComments>, added: ReadonlyMap<string, ReadonlySet<string>>): void {
  // shortcut: past EVICTED_MAX_FILES the oldest records go, and a copy still
  // open on such a file reads its absence as removal; key records by holder
  // if that many evicted files with open panels shows up.
  const keys = Object.keys(evicted)
  for (const k of keys.slice(0, Math.max(0, keys.length - EVICTED_MAX_FILES))) delete evicted[k]
  const ids = Object.fromEntries(Object.entries(evicted).map(([k, owed]) => [k, Object.keys(owed)]))
  if (Object.keys(ids).length === 0) safeRemoveItem(EVICTED_KEY)
  else if (!safeSetItem(EVICTED_KEY, JSON.stringify(ids))) {
    safeRemoveItem(EVICTED_TEXT_KEY)
    safeSetItem(EVICTED_KEY, JSON.stringify(ids))
    return
  }

  const snapshots = (without: ReadonlyMap<string, ReadonlySet<string>>) => Object.fromEntries(Object.entries(evicted)
    .map(([filePath, owed]) => [filePath, Object.fromEntries(Object.entries(owed)
      .filter((entry): entry is [string, InlineComment] => entry[1] !== null && !without.get(filePath)?.has(entry[0])))])
    .filter(([, owed]) => Object.keys(owed).length > 0))
  const text = snapshots(new Map())
  if (Object.keys(text).length === 0) { safeRemoveItem(EVICTED_TEXT_KEY); return }
  if (safeSetItem(EVICTED_TEXT_KEY, JSON.stringify(text))) return
  const previousText = snapshots(added)
  if (Object.keys(previousText).length > 0 && safeSetItem(EVICTED_TEXT_KEY, JSON.stringify(previousText))) return
  safeRemoveItem(EVICTED_TEXT_KEY)
}

/** Save `drafts`; once the write sticks, record what the cap evicted, and
 *  take off `filePath`'s record the ids this write settled (now stored, or
 *  removed by the caller). The rest stay owed to another copy that still
 *  holds them unchanged. */
function saveNoting(drafts: Record<string, InlineComment[]>, filePath: string, settled: Iterable<string>): boolean {
  const listsBefore = Object.entries(drafts).map(([k, v]) => [k, v] as const)
  const ok = store.save(drafts)
  if (!ok) return false
  const evicted = loadEvicted()
  let changed = false
  if (evicted[filePath]) {
    const owed = evicted[filePath]
    for (const id of settled) {
      if (id in owed) { delete owed[id]; changed = true }
    }
    if (Object.keys(owed).length === 0) delete evicted[filePath]
  }
  const added = new Map<string, Set<string>>()
  for (const [k, list] of listsBefore) {
    if (k in drafts) continue
    // A file evicted again still owes what its earlier eviction left
    // unsettled; the list it held now is the newer copy of what both have.
    const owed: EvictedComments = { ...evicted[k], ...Object.fromEntries(list.map(c => [c.id, c])) }
    delete evicted[k]
    evicted[k] = owed
    added.set(k, new Set(list.map(c => c.id)))
    changed = true
  }
  if (changed) saveEvicted(evicted, added)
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
 *    copy has since stored or removed it, when it comes back as the evicted
 *    list held it;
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
  const evicted = loadEvicted()[filePath] ?? {}
  const mine = new Set(comments.map(c => c.id))
  const merged: InlineComment[] = []
  for (const c of comments) {
    const was = baseline.get(c.id)
    const theirs = stored.get(c.id)
    if (!was || !sameComment(was, c)) merged.push(c)
    else if (theirs) merged.push(theirs)
    else if (c.id in evicted) merged.push(evicted[c.id] ?? c)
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
  const evicted = loadEvicted()[filePath] ?? {}
  const sent = (local[filePath] ?? []).filter(c => {
    if (!delivered(c)) return false
    const snapshot = evicted[c.id]
    return snapshot === null || snapshot === undefined || delivered(snapshot)
  }).map(c => c.id)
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
