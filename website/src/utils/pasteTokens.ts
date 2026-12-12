import { safeGetItem, safeSetItem } from './safeStorage'
import { mergeRecoveredDraft } from './chatDrafts'
import { knowledgeEnvelopeEndInRow } from './knowledgeEnvelope'
import { fenceCodePaste, onOwnLines, startsWithFence } from '../components/composerCodePaste'
/**
 * Paste-token utilities.
 *
 * Large pastes into the chat input are collapsed into inline tokens of the
 * form `⌜ Paste #N · M lines ⌟` so the textarea stays readable. Pairing a
 * token occurrence in text to its backing PasteBlock is by the block's stable
 * `id`, carried in the token as an ENTIRELY INVISIBLE run of zero-width code
 * points right after `#N` (see {@link encodeIdInvisible}). Every character of
 * the carried id is zero-width, so the token renders byte-for-byte as
 * `[ Paste #N · M lines ]` to the user — nothing of the id is visible — while
 * the regex still recovers a durable key. `seq` restarts at 1 once a send
 * clears the blocks, so it is a display number only, never the addressing key.
 *
 * Legacy tokens in the old `#N`-only form (no invisible id) are still resolved
 * by seq as a migration fallback, so sent transcripts, per-slot drafts and the
 * paste-draft store written before this change keep working.
 *
 * Seq numbers are stable once assigned — if the user deletes token #2 and
 * pastes again, the new block is assigned a fresh seq (max+1), not renumbered.
 */

/** A collapsed paste block stored alongside the input/message. */
export interface PasteBlock {
  id: string       // unique id (React key AND the token's invisible addressing key)
  seq: number      // display-only per-session number visible in the token (`#N`)
  lines: number    // line count displayed in the token (`M lines`)
  content: string  // original pasted text
}

export const PASTE_THRESHOLD_LINES = 3
export const PASTE_THRESHOLD_CHARS = 200

// Zero-width code points used to carry the id invisibly. All three render as
// nothing and have zero advance width, so the token the user reads is
// unchanged, and they survive the app's own round-trips (localStorage drafts,
// the sent transcript, re-collapse). The id bits ride on U+200B (ZERO WIDTH
// SPACE = bit 0) and U+200C (ZERO WIDTH NON-JOINER = bit 1); U+2063 (INVISIBLE
// SEPARATOR) fences the run so the regex can bound it unambiguously. The run
// sits right after `#N` and before ` · M lines ]`, never trailing, so
// trailing-whitespace trimming never touches it.
const PASTE_ID_FENCE = '\u2063'
const PASTE_ID_BIT0 = '\u200b'
const PASTE_ID_BIT1 = '\u200c'

/** Encode an ASCII id as a fenced, fully zero-width run: each char's code point
 *  (0–127) as 7 bits MSB-first over {@link PASTE_ID_BIT0}/{@link PASTE_ID_BIT1},
 *  wrapped in {@link PASTE_ID_FENCE}. `makePasteId` emits base-36 (`[a-z0-9]`),
 *  all ASCII. Returns '' for an empty id so the token stays legacy-shaped. */
export function encodeIdInvisible(id: string): string {
  if (!id) return ''
  let bits = ''
  for (let i = 0; i < id.length; i++) {
    const code = id.charCodeAt(i) & 0x7f
    for (let b = 6; b >= 0; b--) bits += (code >> b) & 1 ? PASTE_ID_BIT1 : PASTE_ID_BIT0
  }
  return `${PASTE_ID_FENCE}${bits}${PASTE_ID_FENCE}`
}

/** Inverse of {@link encodeIdInvisible}: decode a bare bit run (no fences) back
 *  to the ASCII id. Returns '' when the run is not a whole number of 7-bit
 *  groups (corruption) so a malformed token resolves to nothing rather than a
 *  wrong block. */
export function decodeIdInvisible(bits: string): string {
  if (!bits || bits.length % 7 !== 0) return ''
  let out = ''
  for (let i = 0; i < bits.length; i += 7) {
    let code = 0
    for (let b = 0; b < 7; b++) {
      const ch = bits[i + b]
      if (ch === PASTE_ID_BIT1) code = (code << 1) | 1
      else if (ch === PASTE_ID_BIT0) code = code << 1
      else return ''
    }
    out += String.fromCharCode(code)
  }
  return out
}

/**
 * Global regex for token occurrences. (1)=seq, (2)=the invisible id bit run
 * (optional — absent on legacy `#N`-only tokens), (3)=lines. The id run sits
 * between two U+2063 fences right after `#N`; the fences are matched but not
 * captured. Decode group 2 with {@link decodeIdInvisible}.
 */
export const PASTE_TOKEN_REGEX = /\[ Paste #(\d+)(?:\u2063([\u200b\u200c]+)\u2063)? · (\d+) lines \]/g

export function formatToken(block: PasteBlock): string {
  return `[ Paste #${block.seq}${encodeIdInvisible(block.id)} · ${block.lines} lines ]`
}

export function shouldCollapse(text: string): boolean {
  if (!text) return false
  return countLines(text) >= PASTE_THRESHOLD_LINES || text.length >= PASTE_THRESHOLD_CHARS
}

export function countLines(text: string): number {
  if (!text) return 0
  return text.split('\n').length
}

/** React-only id; not embedded in token. */
export function makePasteId(): string {
  const t = Date.now().toString(36)
  const r = Math.floor(Math.random() * 1296).toString(36).padStart(2, '0')
  return `${t}${r}`
}

/** Next seq for a new paste = max existing + 1, starting at 1. */
export function nextSeq(blocks: PasteBlock[]): number {
  let max = 0
  for (const b of blocks) { if (b.seq > max) max = b.seq }
  return max + 1
}

/**
 * Re-sequence `carried` blocks whose `seq` is already taken by `used`, and rewrite
 * their markers in `text` to match.
 *
 * Markers resolve by `seq` alone, so re-using a seq makes two blocks collapse onto
 * one on expansion — one blob's content is sent twice and the other is dropped.
 * Rewriting must therefore happen in a SINGLE right-to-left pass over the located
 * ranges: a naive per-block `split/join` re-matches markers an earlier iteration
 * just emitted (the needle `[ Paste #N · M lines ]` collides whenever two blocks
 * share a line count), which cascades every marker onto the last block.
 *
 * `used` is mutated to include the assigned seqs. Blocks keep their identity and
 * content; only `seq` changes, and only when it has to.
 */
export function remapCarriedBlocks(
  text: string,
  carried: PasteBlock[],
  used: Set<number>,
): { text: string; blocks: PasteBlock[] } {
  let free = 0
  for (const v of used) if (v > free) free = v
  free += 1
  const remap = new Map<number, number>()
  const blocks: PasteBlock[] = []
  for (const b of carried) {
    // Re-derive `free` against `used` on every allocation. A block that KEEPS its
    // seq also lands in `used`, so a single max()-seed goes stale the moment a kept
    // seq is >= free — and the next block needing a new seq would be handed one the
    // kept block already holds, recreating the duplicate this function exists to
    // prevent. (Reachable when the live list has a seq gap, e.g. after a paste chip
    // is deleted, then a second failed recovery runs.)
    while (used.has(free)) free++
    const seq = used.has(b.seq) ? free++ : b.seq
    used.add(seq)
    if (seq !== b.seq) remap.set(b.seq, seq)
    blocks.push(seq === b.seq ? b : { ...b, seq })
  }
  if (!remap.size) return { text, blocks }
  // Right-to-left so each splice leaves the earlier ranges' offsets valid, and so
  // no marker written by this pass is ever re-examined.
  let out = text
  const ranges = findTokenRanges(text, carried)
  for (let i = ranges.length - 1; i >= 0; i--) {
    const { start, end, block } = ranges[i]
    const mapped = remap.get(block.seq)
    if (mapped === undefined) continue
    out = out.slice(0, start) + formatToken({ ...block, seq: mapped }) + out.slice(end)
  }
  return { text: out, blocks }
}

/**
 * Bring the blocks behind a payload being handed back (`carried`, the ones its
 * tokens in `text` point at) into a composer that already holds `kept` blocks.
 *
 * The one owner of the recovery rule every composer host applies: a carried
 * block the composer already holds (same id — the clear had not flushed when
 * the payload was captured, or an undo put it back) is not added twice AND its
 * token is dropped from the payload text, since the composer already shows
 * that token — appending a second one would make the retry send the paste
 * twice. The rest go through {@link remapCarriedBlocks} so a colliding `seq`
 * gets a fresh number and its token in `text` is rewritten. Returns the text to
 * merge (`text`, held tokens stripped), the same payload with every token still
 * in place (`full`, for the exact-duplicate test — see {@link mergeCarriedDraft})
 * and the full block list to install (kept first, then the carried ones).
 */
export interface CarriedPastes { text: string; full: string; pastes: PasteBlock[] }

export function carryPastes(text: string, carried: PasteBlock[], kept: PasteBlock[]): CarriedPastes {
  if (!carried.length) return { text, full: text, pastes: kept }
  const keptIds = new Set(kept.map(b => b.id))
  const fresh = carried.filter(b => !keptIds.has(b.id))
  let payload = text
  // Strip a held block's token from the payload so the composer never shows it
  // twice. A new-form token carries the block id, so the strip below resolves
  // it precisely. A LEGACY token (`#N`, no id) can only match by seq and is
  // ambiguous when a fresh carried block shares that seq — attributing it to
  // the held block would wrongly swallow the fresh one's token, so a held block
  // whose seq a fresh block also claims is left in place (its legacy token then
  // flows through the re-sequencing path with the fresh blocks).
  const freshSeqs = new Set(fresh.map(b => b.seq))
  const held = carried.filter(b => keptIds.has(b.id) && !freshSeqs.has(b.seq))
  if (held.length) {
    // Right-to-left, so each splice leaves the earlier ranges' offsets valid.
    const ranges = findTokenRanges(payload, held)
    for (let i = ranges.length - 1; i >= 0; i--) {
      const { start, end } = ranges[i]
      // Take the token's own line break with it, so no blank line is left behind.
      const eatNewline = payload[end] === '\n' ? 1 : 0
      payload = payload.slice(0, start) + payload.slice(end + eatNewline)
    }
  }
  // `remapCarriedBlocks` mutates the seq set it is given, so each pass gets its
  // own copy and both assign the same numbers.
  const keptSeqs = kept.map(b => b.seq)
  const { text: remapped, blocks } = remapCarriedBlocks(payload, fresh, new Set(keptSeqs))
  const full = payload === text ? remapped : remapCarriedBlocks(text, fresh, new Set(keptSeqs)).text
  return { text: remapped, full, pastes: [...kept, ...blocks] }
}

/** The blocks the draft's tokens point at that `kept` lost, taken from `sent` by id, or by seq for a legacy token. Each keeps the
 *  seq its token shows now, since applying the payload earlier may have renumbered it. */
export function restoreMissingBlocks(text: string, kept: PasteBlock[], sent: PasteBlock[]): PasteBlock[] {
  if (!text || !sent.length) return kept
  const have = new Set(kept.map(b => b.id))
  const out = kept.slice()
  for (const { start, end, block } of findTokenRanges(text, sent)) {
    if (have.has(block.id)) continue
    have.add(block.id)
    out.push({ ...block, seq: Number(new RegExp(PASTE_TOKEN_REGEX.source).exec(text.slice(start, end))![1]) })
  }
  return out.length === kept.length ? kept : out
}

/**
 * Put a carried payload back into a composer's text under the shared recovery
 * rule. The exact-duplicate test runs against the payload WITH its tokens
 * (`full`): an undo that put the whole payload back — tokens included — is the
 * case the equality exists for, and the stripped text alone would never equal
 * it. Anything else appends the stripped text, so a held block's token is not
 * shown twice and a retry cannot send the paste twice.
 */
export function mergeCarriedDraft(keep: string | null | undefined, carried: CarriedPastes): string {
  const existing = keep ?? ''
  if (existing.trim() && existing.trim() === carried.full.trim()) return existing
  return mergeRecoveredDraft(existing, carried.text)
}

/**
 * Ranges for each token that resolves to a block in `blocks`, in document order.
 *
 * A token is resolved by its invisible `id` fence when present — the primary
 * key — so a recalled message's token for block A never resolves to a different
 * draft's block B even when both display `#1` (seq restarts at 1 after a send).
 * A new-form token whose id names no live block does NOT resolve; it stays
 * literal text rather than mis-pairing.
 *
 * A legacy token with no id fence (`#N`, written before id-addressing) falls
 * back to `seq`, but only when exactly one live block owns that seq. Several
 * live blocks sharing the seq make a bare legacy token ambiguous, so it is left
 * unresolved rather than guessed — guessing is the wrong-content splice this
 * change exists to prevent.
 */
export function findTokenRanges(
  text: string,
  blocks: PasteBlock[],
): Array<{ start: number; end: number; block: PasteBlock }> {
  if (!text || !blocks.length) return []
  const byId = new Map(blocks.map(b => [b.id, b]))
  const bySeq = new Map<number, PasteBlock[]>()
  for (const b of blocks) {
    const arr = bySeq.get(b.seq)
    if (arr) arr.push(b); else bySeq.set(b.seq, [b])
  }
  const out: Array<{ start: number; end: number; block: PasteBlock }> = []
  PASTE_TOKEN_REGEX.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = PASTE_TOKEN_REGEX.exec(text)) !== null) {
    let block: PasteBlock | undefined
    if (m[2] !== undefined) {
      // The token carries a fenced id run. Resolve by the decoded id ONLY — a
      // run that decodes to nothing (corrupted/garbled, e.g. clipboard text
      // altered outside the app) must stay unresolved, NOT fall back to seq:
      // the seq fallback could pair it to a live same-seq block and splice that
      // block's content in. The seq fallback is for LEGACY tokens that never
      // carried an id, which is `m[2] === undefined`.
      const id = decodeIdInvisible(m[2])
      if (id) block = byId.get(id)
    } else {
      // Legacy `#N`-only token (no id run): resolve by seq, but only when
      // exactly one live block owns it; an ambiguous seq is left unresolved.
      const candidates = bySeq.get(Number(m[1]))
      if (candidates && candidates.length === 1) block = candidates[0]
    }
    if (block) out.push({ start: m.index, end: m.index + m[0].length, block })
  }
  return out
}

export function tokenRangeAt(
  text: string,
  blocks: PasteBlock[],
  caret: number,
): { start: number; end: number; block: PasteBlock } | null {
  for (const r of findTokenRanges(text, blocks)) {
    if (caret >= r.start && caret <= r.end) return r
  }
  return null
}

export function pruneBlocks(text: string, blocks: PasteBlock[]): PasteBlock[] {
  if (!blocks.length) return blocks
  const survivors = new Set(findTokenRanges(text, blocks).map(r => r.block.id))
  const next = blocks.filter(b => survivors.has(b.id))
  return next.length === blocks.length ? blocks : next
}

/** The text a token at [start, end) of `text` expands to: the block's
 *  content, with a fenced block moved onto lines of its own. */
export function blockExpansion(text: string, start: number, end: number, block: PasteBlock): string {
  if (!startsWithFence(block.content)) return block.content
  return onOwnLines(block.content, text.slice(Math.max(0, start - 1), start), text.slice(end, end + 1))
}

export function expandAll(text: string, blocks: PasteBlock[]): string {
  if (!text || !blocks.length) return text
  const ranges = findTokenRanges(text, blocks)
  if (!ranges.length) return text
  let out = text
  for (let i = ranges.length - 1; i >= 0; i--) {
    const r = ranges[i]
    out = out.slice(0, r.start) + blockExpansion(out, r.start, r.end, r.block) + out.slice(r.end)
  }
  return out
}

/** The fenced form of `text` pasted after `before`, or null to paste it as it is.
 *  The decision reads `before` with its chips expanded, as the draft is sent.
 *  Returns null while `fencePastedCode` (Settings > Chat > Paste Code as a
 *  Code Block) is off. */
export function fenceCodePasteInDraft(
  text: string,
  before: string,
  blocks: PasteBlock[],
  editorData: string,
  fencePastedCode: boolean,
): string | null {
  if (!fencePastedCode) return null
  return fenceCodePaste(text, { editorData, draftBeforeCaret: expandAll(before, blocks) })
}

/**
 * Inverse of {@link expandAll}: given fully-expanded content and its backing
 * blocks, substitute each block's verbatim content back to its
 * `[ Paste #N · M lines ]` token.
 *
 * This is the render-time safety net for history load. The backend stores and
 * re-serves the EXPANDED content (what the LLM saw) alongside `meta.pastes`.
 * `mergePreservedPastes` only re-collapses when it can match against an
 * in-memory optimistic bubble or a localStorage side-table entry — both of
 * which are absent on a fresh tab or after the side-table evicts the entry.
 * When that happens a multi-hundred-KB paste is otherwise handed raw to the
 * markdown renderer, which parses + lays out tens of thousands of lines on the
 * main thread and freezes the tab. Because the
 * blocks travel with the message, re-collapse can be derived deterministically
 * from `content` + `meta.pastes` with no external state.
 *
 * Replaces the FIRST non-overlapping occurrence of each block in document
 * order, so repeated sends of the same paste each collapse to their own token.
 * A block whose content is not found verbatim is skipped (that region renders
 * as-is). Text before `from` is kept verbatim (e.g. a recorded knowledge head).
 * Returns `content` unchanged when nothing matched.
 */
export function recollapsePastes(content: string, blocks: PasteBlock[], from = 0): string {
  if (!content || !blocks.length) return content
  interface Hit { start: number; end: number; block: PasteBlock }
  const hits: Hit[] = []
  const claimed: Array<[number, number]> = []
  // First occurrence of `needle` not already claimed by an earlier block
  // (handles the rare case where one paste's content is a substring of
  // another's). Returns -1 when every occurrence overlaps a claim or none exist.
  const firstUnclaimed = (needle: string): number => {
    if (!needle) return -1
    let searchFrom = from
    while (searchFrom <= content.length) {
      const idx = content.indexOf(needle, searchFrom)
      if (idx < 0) return -1
      if (!claimed.some(([s, e]) => idx < e && idx + needle.length > s)) return idx
      searchFrom = idx + 1
    }
    return -1
  }
  for (const b of blocks) {
    if (!b.content) continue
    // Prefer a verbatim match. Fall back to the trailing-whitespace-trimmed
    // block content: the backend strips trailing whitespace from the stored
    // message (mergePreservedPastes keys on trimEnd() for the same reason), so
    // a paste that was the LAST thing in the message loses its own trailing
    // newline/spaces and won't match verbatim — without the fallback the huge
    // paste falls through to the raw markdown renderer and the freeze it guards
    // against is not prevented for that shape. Verbatim is tried fully first so
    // an interior block (whose trailing whitespace is preserved) is unaffected.
    const trimmed = b.content.trimEnd()
    let needle = b.content
    let idx = firstUnclaimed(needle)
    if (idx < 0 && trimmed && trimmed !== b.content) {
      needle = trimmed
      idx = firstUnclaimed(needle)
    }
    if (idx < 0) continue
    const end = idx + needle.length
    hits.push({ start: idx, end, block: b })
    claimed.push([idx, end])
  }
  if (!hits.length) return content
  hits.sort((a, b) => a.start - b.start)
  let out = ''
  let pos = 0
  for (const h of hits) {
    if (h.start < pos) continue // defensive: an overlap survived the claim check
    out += content.slice(pos, h.start) + formatToken(h.block)
    pos = h.end
  }
  out += content.slice(pos)
  return out
}

/**
 * Merge preserved paste state from `existing` onto `incoming` (from backend
 * refresh). For each user message in `existing` with `meta.pastes`, the
 * tokenized content + pastes are re-applied to the matching incoming user
 * message. Matched in priority order: (1) exact `meta.sendId` identity, then
 * (2) expansion equality (`expandAll(old.content, old.pastes) === new.content`),
 * consumed FIFO so repeated sends don't collide. Id identity runs first so a
 * repeated paste sent with different files cannot have its FIFO entry consumed
 * by the wrong send.
 *
 * Falls back to the localStorage side table populated by `saveStoredPaste`
 * (read once per merge) for messages that have no in-memory counterpart (e.g.
 * after page reload or chat switch), for a row whose `sendId` saved it, and
 * finally to self-contained re-collapse from the row's own `meta.pastes`.
 *
 * Why: the backend only sees/stores the LLM-facing expanded text. Without
 * this merge, the user bubble would "expand" to full text as soon as the
 * refreshSlot after chat_done replaces the optimistic message.
 */
export function mergePreservedPastes<M extends { role: string; content: string; meta?: Record<string, unknown> }>(
  existing: readonly M[],
  incoming: M[],
): M[] {
  type PreservedEntry = { content: string; pastes: PasteBlock[]; expanded: string; files: string[] | null; mid: string }
  const preserved: PreservedEntry[] = []
  // Id-keyed preservation, keyed on the stable `meta.sendId` the plain-send and
  // steer paths both stamp (and the backend re-serves `sendId` on the persisted
  // row — but NOT `meta.pastes`, which the backend never stores).
  // This is the resolution that must NOT regress: once ANY earlier reconcile
  // established `meta.pastes` on a row, every later reconcile of the same send
  // keeps it — even when the in-memory FIFO queue has been consumed and the
  // localStorage side table has evicted the entry (200-entry / 30-day cap). A
  // row whose pastes come and go across reconciles is exactly what makes the
  // chip flip to raw text and back as the virtualized transcript remounts it on
  // scroll; carrying by id keeps the representation stable and remount-proof.
  // Each id maps to the SAME entry object that is pushed into the FIFO queue,
  // so an id hit can splice that entry out of the queue — otherwise the entry
  // stays FIFO-matchable and a later id-less row with identical expanded
  // content would inherit this send's pastes/files (a cross-row leak).
  const byId = new Map<string, PreservedEntry>()
  // One read of the side table for the whole merge, not one per user row.
  const storedForSend = storedPasteForSendLookup()
  for (const m of existing) {
    const pastes = (m.meta?.pastes as PasteBlock[] | undefined) || []
    if (m.role === 'user' && pastes.length) {
      const files = (m.meta?.files as string[] | undefined) ?? null
      // Normalize trailing whitespace — the backend strips it before storing,
      // so our expanded text (which may have a trailing newline/space from the
      // token + newline pattern) won't match the incoming content byte-for-byte.
      const entry: PreservedEntry = {
        content: m.content,
        pastes,
        expanded: expandAll(m.content, pastes).trimEnd(),
        files,
        mid: typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : '',
      }
      preserved.push(entry)
      const sid = typeof m.meta?.sendId === 'string' && m.meta.sendId ? m.meta.sendId : ''
      // First writer wins per sendId: a duplicate sendId is anomalous, and the
      // earliest row is the authoritative resolution to carry forward.
      if (sid && !byId.has(sid)) byId.set(sid, entry)
    }
  }
  const queue = preserved.slice()
  const incomingSid = (m: M): string =>
    typeof m.meta?.sendId === 'string' && m.meta.sendId ? m.meta.sendId : ''
  const incomingMid = (m: M): string =>
    typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : ''
  // A backend-served user message that carries its own `meta.pastes` but whose
  // content is still fully expanded (no `[ Paste #N ]` token) needs fallback 3
  // (self-contained re-collapse) even when there is no optimistic bubble and no
  // side-table hit — so it must NOT be short-circuited away.
  const needsSelfCollapse = (m: M): boolean => {
    if (m.role !== 'user') return false
    const own = (m.meta?.pastes as PasteBlock[] | undefined) || []
    return own.length > 0 && findTokenRanges(m.content, own).length === 0
  }
  // Short-circuit: if no existing user messages have paste metadata AND no
  // incoming user message has a matching entry in the localStorage side table
  // AND none needs self-contained re-collapse, return the `incoming` array
  // reference unchanged. This preserves reference equality for callers that use
  // Object.is / toBe checks, and avoids an unnecessary array allocation in the
  // common no-pastes case.
  if (
    !queue.length &&
    !byId.size &&
    !incoming.some(m => m.role === 'user' && storedForSend(m.content.trimEnd(), m.meta?.sendId)) &&
    !incoming.some(needsSelfCollapse)
  ) {
    return incoming
  }
  return incoming.map(m => {
    if (m.role !== 'user') return m
    // Set when a reused-sendId mid-conflict proves the held entry belongs to a
    // DIFFERENT row: this row then bypasses the FIFO content match too, so it
    // cannot inherit the foreign entry's pastes by coincidental expansion
    // equality — while the entry stays in the queue for its true owner row.
    let skipFifo = false
    // 1) Id-keyed carry-forward — keyed on the stable `meta.sendId` both send
    // paths stamp and the backend re-serves. This MUST run before the FIFO
    // match (2): FIFO matches purely on expansion-equality, so when the same
    // paste text is sent twice with DIFFERENT files it would consume the wrong
    // optimistic entry for a later send (and surface the older send's
    // attachment) before any `sendId` lookup. An exact id match is the precise
    // identity, so it wins. Once ANY earlier reconcile established `meta.pastes`
    // on a row, every later reconcile of the same send keeps it — even when the
    // FIFO queue is empty (plain refresh/chat-switch) and the localStorage side
    // table (3) has evicted the entry (200-entry / 30-day cap). A row whose
    // pastes come and go across reconciles is exactly what flips the chip to
    // raw text and back as the virtualized transcript remounts it on scroll;
    // carrying by id keeps the representation stable and remount-proof.
    const sid = incomingSid(m)
    if (sid) {
      const held = byId.get(sid)
      // Guard against a reused sendId naming two DIFFERENT persisted rows. The
      // server-minted `meta.mid` is the stable per-row identity; a client could
      // (maliciously or by a bug) reuse another row's `sendId` while carrying a
      // different paste body, and an older-history merge would then match by id
      // and hand the older row the newer row's pastes/files. When BOTH rows
      // carry a non-empty `mid` and they DIFFER, they are provably different
      // rows — skip the id path and fall through to the content-/cache-keyed
      // routes. A missing `mid` on either side (the optimistic pre-confirm
      // window, where carry-forward is exactly what prevents the chip flip)
      // leaves the sendId match intact.
      const midHeld = held ? held.mid : ''
      const midIn = incomingMid(m)
      const midConflict = !!held && !!midHeld && !!midIn && midHeld !== midIn
      if (held && midConflict) {
        // Proven-different rows share a reused sendId. The held entry belongs
        // to a DIFFERENT persisted row (different mid), so skip the id path for
        // THIS row and let it resolve via the content-/cache-keyed routes
        // below. Do NOT evict the held entry: a later row carrying the matching
        // mid is the entry's true owner, and evicting here would strand it
        // (dropping that row's pastes and, for a merged/large paste, rendering
        // it expanded). Bypass FIFO for only this conflicting row instead.
        skipFifo = true
      } else if (held) {
        const newMeta: Record<string, unknown> = { ...m.meta, pastes: held.pastes }
        if (held.files && held.files.length) newMeta.files = held.files
        // Consume the held entry from BOTH the id map and the FIFO queue once
        // we commit to using it. Leaving it in `queue` would let a later
        // id-less row with identical expanded content match it by expansion
        // equality (fallback 2) and inherit this send's pastes/files — a
        // cross-row leak. Deleting the id key keeps a second row sharing this
        // sendId from double-consuming it. Only consume on a path that actually
        // returns the carried pastes; if neither form below applies we fall
        // through WITHOUT consuming, leaving the entry available to the FIFO
        // and side-table routes.
        const consumeHeld = () => {
          byId.delete(sid)
          const qi = queue.indexOf(held)
          if (qi >= 0) queue.splice(qi, 1)
        }
        // Choose a content form that is NEVER the raw expanded wire text:
        //  - held content expands to the incoming text  → use held (keeps a
        //    collapsed chip collapsed; identical to the last-shown render);
        //  - otherwise the incoming wire text diverges from the bubble text.
        //    Prefer the exact side-table entry keyed on the wire text, because
        //    the composer saved the TRUE display form there (saveStoredPaste
        //    stores the LLM wire text as the key and the display text as the
        //    value). The wire text can contain send-only material the bubble
        //    never showed — attached-file markers, and critically a prepended
        //    `[KNOWLEDGE CONTEXT …]` block — so reconstructing the display from
        //    the wire via recollapsePastes would fold only the paste body and
        //    leave that injected block visible in the bubble. The side table's
        //    displayTxt has none of it. Only if the side table misses do we
        //    fall back to a generic re-collapse (attached-file-marker case with
        //    no stored entry), and only if that folds a token.
        // Reuse the entry's precomputed `expanded` (built identically from the
        // same content/pastes, never mutated) instead of re-materializing a
        // potentially multi-hundred-KB paste body on the main thread per
        // reconcile just to run one equality check.
        const heldExpanded = held.expanded
        if (heldExpanded === m.content.trimEnd()) {
          consumeHeld()
          return { ...m, content: held.content, meta: newMeta }
        }
        const storedForWire = storedForSend(m.content.trimEnd(), sid)
        if (storedForWire) {
          consumeHeld()
          const sideMeta: Record<string, unknown> = { ...m.meta, pastes: storedForWire.pastes }
          const sideFiles = (storedForWire.files && storedForWire.files.length)
            ? storedForWire.files
            : (held.files && held.files.length ? held.files : null)
          if (sideFiles) sideMeta.files = sideFiles
          return { ...m, content: storedForWire.displayTxt, meta: sideMeta }
        }
        // A knowledge-prefixed send carries a `[KNOWLEDGE CONTEXT …]` envelope
        // in the wire text only (never the bubble). We do NOT wholesale-restore
        // held.content here: a busy-drain can fold several queued messages into
        // ONE reconciled row, so this row's content may contain OTHER messages'
        // text beside the knowledge send — returning held.content would drop
        // them from the transcript permanently. Fall through to a generic
        // re-collapse that folds only the paste tokens and preserves all other
        // merged content.
        const recollapsed = recollapsePastes(m.content, held.pastes,
          knowledgeEnvelopeEndInRow(m.content, m.meta))
        if (recollapsed !== m.content) {
          consumeHeld()
          return { ...m, content: recollapsed, meta: newMeta }
        }
        // No token could be folded in — do not clobber or consume; try the
        // routes below.
      }
    }
    // 2) In-memory FIFO preservation (optimistic bubble still present)
    if (queue.length && !skipFifo) {
      // Compare against trimEnd()'d incoming content — backend strips trailing
      // whitespace on storage, so our expanded text (pre-strip) wouldn't match.
      const incomingTrimmed = m.content.trimEnd()
      const idx = queue.findIndex(p => p.expanded === incomingTrimmed)
      if (idx >= 0) {
        const match = queue.splice(idx, 1)[0]
        const newMeta: Record<string, unknown> = { ...m.meta, pastes: match.pastes }
        // meta.files is lost on the backend-served message — preserve it
        // from the existing optimistic bubble so file chips stay clickable.
        if (match.files && match.files.length) newMeta.files = match.files
        return { ...m, content: match.content, meta: newMeta }
      }
    }
    // 3) localStorage side table, for a row whose sendId saved the entry
    const stored = storedForSend(m.content.trimEnd(), m.meta?.sendId)
    if (stored) {
      const newMeta: Record<string, unknown> = { ...m.meta, pastes: stored.pastes }
      if (stored.files && stored.files.length) newMeta.files = stored.files
      return { ...m, content: stored.displayTxt, meta: newMeta }
    }
    // 4) Self-contained re-collapse. When a row still carries `meta.pastes`
    // from an earlier in-session reconcile but its content is fully expanded
    // (fresh reconcile, side table evicted), fold the message's own blocks back
    // into `[ Paste #N ]` tokens. Without this a huge paste stays expanded in
    // state and the virtualizer measures / the renderer parses hundreds of KB
    // on the main thread, freezing the tab. NOTE: the backend does NOT persist
    // `meta.pastes` on the chat row (it only reads the field to build the LLM
    // prompt), so a cold load / fresh tab / reload serves the row WITHOUT
    // `meta.pastes` and this route cannot fire — see the known-limit note in
    // the PR description. The in-session chip stability is carried by route 1
    // (sendId) above.
    const ownPastes = (m.meta?.pastes as PasteBlock[] | undefined) || []
    if (ownPastes.length && !findTokenRanges(m.content, ownPastes).length) {
      const collapsed = recollapsePastes(m.content, ownPastes,
        knowledgeEnvelopeEndInRow(m.content, m.meta))
      if (collapsed !== m.content) return { ...m, content: collapsed }
    }
    return m
  })
}

/**
 * Fold expanded content back to its tokens when the blocks' ORDER in the text
 * is known, or refuse. `blocks` is the blocks in token order (the order the
 * composer's display text had them); each body is looked for at or after the
 * end of the one before it, so a body that is a prefix of a later sibling's
 * cannot claim that sibling's start, and the later one cannot claim an earlier
 * body plus the text after it. {@link recollapsePastes} cannot tell those
 * apart from the text alone, which is fine for a bubble that only draws the
 * chip; a surface that EDITS the folded text and expands the tokens again
 * (the queue card) needs the attribution right, or a deleted token takes a
 * sibling's text with it.
 *
 * The order alone does not settle a body that also stands in the text as
 * plain words (a paste expanded in place, then pasted again collapsed): the
 * token could sit on either copy, and an edit that deletes it would remove
 * the wrong one. So the fold is accepted only when exactly ONE placement of
 * all the blocks, in order, exists; a second complete placement refuses it.
 * An occurrence inside a later sibling's body is not a second placement,
 * because that sibling then finds no body after it.
 *
 * Verbatim first, then the body with trailing whitespace off (the gateway
 * strips it from a stored message). Returns null when a body is not found in
 * order, when the placement is ambiguous, or when the fold does not expand
 * back to `content` (trailing whitespace aside), so the caller shows the
 * text as sent instead.
 */
/** Every start of `needle` in `text`, overlapping ones included, in one pass
 *  over each (Knuth-Morris-Pratt). A repeated `indexOf` from each hit
 *  re-compares the whole needle at every position, which for a body of
 *  thousands of identical lines standing at thousands of positions is the
 *  product of the two; this stays at their sum. */
export function allOccurrences(text: string, needle: string): number[] {
  const out: number[] = []
  const m = needle.length
  if (!m || m > text.length) return out
  // fail[i]: length of the longest proper prefix of needle[0..i] that is also its suffix.
  const fail = new Int32Array(m)
  for (let i = 1, k = 0; i < m; i++) {
    while (k > 0 && needle.charCodeAt(i) !== needle.charCodeAt(k)) k = fail[k - 1]
    if (needle.charCodeAt(i) === needle.charCodeAt(k)) k++
    fail[i] = k
  }
  for (let i = 0, k = 0; i < text.length; i++) {
    while (k > 0 && text.charCodeAt(i) !== needle.charCodeAt(k)) k = fail[k - 1]
    if (text.charCodeAt(i) === needle.charCodeAt(k)) k++
    if (k === m) { out.push(i - m + 1); k = fail[k - 1] }
  }
  return out
}

export function foldPastesInOrder(content: string, blocks: PasteBlock[]): string | null {
  if (!content || !blocks.length || blocks.some(b => !b.content)) return null
  const end = content.trimEnd().length
  // Every place a body stands in the text, scanned ONCE per distinct body:
  // verbatim anywhere, and with its trailing whitespace off only where the
  // text ENDS (the gateway strips trailing whitespace from the stored text,
  // never from the middle). Both forms count toward uniqueness: a verbatim
  // copy earlier in the text must not hide the stripped tail as the other
  // possible placement. A body of repeated lines stands at hundreds of
  // overlapping positions, so the list is built once and sliced by position,
  // never rescanned.
  type Candidate = { at: number; len: number }
  const occurrences = new Map<string, Candidate[]>()
  const allCandidates = (body: string): Candidate[] => {
    const known = occurrences.get(body)
    if (known) return known
    const out: Candidate[] = allOccurrences(content, body).map(at => ({ at, len: body.length }))
    const trimmed = body.trimEnd()
    if (trimmed && trimmed !== body) {
      const at = end - trimmed.length
      if (at >= 0 && content.startsWith(trimmed, at) && !out.some(c => c.at === at)) out.push({ at, len: trimmed.length })
    }
    out.sort((a, b) => a.at - b.at)
    occurrences.set(body, out)
    return out
  }
  // Index of the first candidate at or after `from` (the list is sorted).
  const firstAtOrAfter = (list: Candidate[], from: number): number => {
    let lo = 0
    let hi = list.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (list[mid].at < from) lo = mid + 1; else hi = mid
    }
    return lo
  }
  // The least room the blocks after `i` need, so a placement that leaves
  // less is refused before its tail is searched.
  const roomAfter: number[] = new Array(blocks.length + 1).fill(0)
  for (let i = blocks.length - 1; i >= 0; i--) roomAfter[i] = roomAfter[i + 1] + blocks[i].content.trimEnd().length
  // Complete placements of blocks[i..] from `pos`, counted up to 2, with the
  // first one found (leftmost first, in order). Memoized on (i, pos): many
  // blocks with one body would otherwise re-walk the same failed tails.
  type Placement = { count: number; first: Candidate[] | null }
  const memo = new Map<string, Placement>()
  const place = (i: number, pos: number): Placement => {
    if (i === blocks.length) return { count: 1, first: [] }
    const key = `${i}:${pos}`
    const hit = memo.get(key)
    if (hit) return hit
    let count = 0
    let first: Candidate[] | null = null
    const list = allCandidates(blocks[i].content)
    for (let k = firstAtOrAfter(list, pos); k < list.length; k++) {
      const c = list[k]
      if (c.at + c.len + roomAfter[i + 1] > content.length) break
      const rest = place(i + 1, c.at + c.len)
      if (rest.count && !first && rest.first) first = [c, ...rest.first]
      count += rest.count
      if (count >= 2) break
    }
    const result = { count, first }
    memo.set(key, result)
    return result
  }
  // No placement at all when the bodies cannot even be met left to right
  // (one missing, or standing before the one that precedes it): refused here
  // in one greedy pass, because the search below ends early only on a SECOND
  // complete placement, and with none it would walk every failed pair.
  for (let i = 0, pos = 0; i < blocks.length; i++) {
    const list = allCandidates(blocks[i].content)
    const k = firstAtOrAfter(list, pos)
    if (k === list.length) return null
    pos = list[k].at + list[k].len
  }
  const { count, first } = place(0, 0)
  if (count !== 1 || !first) return null
  let out = ''
  let pos = 0
  first.forEach((c, i) => {
    out += content.slice(pos, c.at) + formatToken(blocks[i])
    pos = c.at + c.len
  })
  out += content.slice(pos)
  return expandAll(out, blocks).trimEnd() === content.trimEnd() ? out : null
}

/* ---- localStorage side table: content-addressed paste preservation ---- */

export const STORE_KEY = 'mc-paste-store-v1'
export const STORE_CAP = 200
// Discard entries not touched within this window. Mirrors the 30-day draft
// TTL (DRAFT_TTL_MS in chatDrafts) so sent-paste rehydration data ages out on
// the same schedule as the unsent drafts it complements.
export const STORE_TTL_MS = 30 * 24 * 60 * 60 * 1000
// Byte ceiling for the serialized store. The STORE_CAP entry count alone does
// NOT bound size — 200 large pastes (logs, files, transcripts) can reach ~5 MB
// and exhaust the localStorage quota, after which every other setItem (e.g.
// saveChatConfig) throws QuotaExceededError and silently breaks the UI. A
// byte-aware LRU keeps only the newest entries that fit. Matches the
// DRAFT_MAX_STORE_BYTES budget the slot-draft stores adopt in.
export const STORE_MAX_BYTES = 2 * 1024 * 1024

// `seq` is a monotonic insertion counter used as the recency tiebreaker.
// `savedAt` (wall-clock ms) is too coarse: a burst of pastes within the same
// millisecond all share a savedAt, and a stable sort would then preserve
// insertion order (oldest-first) — floating the OLDEST entries to the front of
// a "newest-first" sort and evicting newer ones. `seq` is strictly increasing
// per write (derived as max(existing)+1, so it survives reloads), giving an
// unambiguous recency order under sub-millisecond writes.
// `sendIds`: the sends that saved this entry. The text key alone is shared by
// any row with the same text in any chat, e.g. an injected message.
interface StoredPaste { displayTxt: string; pastes: PasteBlock[]; files?: string[]; savedAt: number; seq?: number; sendIds?: string[] }
export const STORE_SEND_IDS_CAP = 20
type Store = Record<string, StoredPaste>

/** True if a stored entry is structurally valid and within the TTL window. */
function isFresh(v: StoredPaste, cutoff: number): boolean {
  return !!v && typeof v.savedAt === 'number' && v.savedAt >= cutoff
}

/** Next monotonic insertion seq = max existing + 1 (1 when empty). Derived from
 *  the store itself so it stays monotonic across page reloads without a
 *  module-level counter that would reset to 0 and collide with persisted seqs. */
function nextStoreSeq(store: Store): number {
  let max = 0
  for (const v of Object.values(store)) {
    if (typeof v.seq === 'number' && v.seq > max) max = v.seq
  }
  return max + 1
}

function readStore(): Store {
  try {
    const raw = safeGetItem(STORE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (typeof parsed !== 'object' || !parsed) return {}
    // Drop entries past the TTL so stale paste content is never rehydrated;
    // the physical removal happens on the next writeStore.
    const cutoff = Date.now() - STORE_TTL_MS
    const fresh: Store = {}
    for (const [k, v] of Object.entries(parsed as Store)) {
      if (isFresh(v, cutoff)) fresh[k] = v
    }
    return fresh
  } catch {
    return {}
  }
}

function writeStore(store: Store): void {
  // Bound the store on three axes, newest-first so the most recent pastes
  // always survive: (1) drop TTL-expired entries, (2) cap entry count, and
  // (3) cap total serialized bytes via a byte-aware LRU. The newest entry is
  // never evicted (the count > 0 guard), even if it alone exceeds the budget.
  const cutoff = Date.now() - STORE_TTL_MS
  const entries = Object.entries(store)
    .filter(([, v]) => isFresh(v, cutoff))
    // Newest first. Tiebreak same-millisecond savedAt by the monotonic `seq`
    // so a burst of writes orders by true insertion recency, not stable-sort
    // insertion order (which would float the oldest entry to the front).
    .sort((a, b) => (b[1].savedAt - a[1].savedAt) || ((b[1].seq ?? 0) - (a[1].seq ?? 0)))
  const kept: Store = {}
  let bytes = 2 // enclosing "{}"
  let count = 0
  for (const [k, v] of entries) {
    if (count >= STORE_CAP) break
    // Approx serialized contribution of this entry: "key":value plus comma.
    const entryBytes = JSON.stringify(k).length + 1 + JSON.stringify(v).length + 1
    if (count > 0 && bytes + entryBytes > STORE_MAX_BYTES) break
    kept[k] = v
    bytes += entryBytes
    count++
  }
  try {
    safeSetItem(STORE_KEY, JSON.stringify(kept))
  } catch { /* quota exceeded or storage unavailable — ignore */ }
}

/** Persist paste tokenization for a message so it survives refresh/chat switch.
 *  Keyed by the fully-expanded content (what the backend stores).
 *  Stores `files` alongside so @-file chips stay clickable after refresh. */
export function saveStoredPaste(
  expandedContent: string,
  displayTxt: string,
  pastes: PasteBlock[],
  files?: string[],
  sendId?: string,
): void {
  if (!pastes.length || !expandedContent) return
  const store = readStore()
  // Key by trimEnd() to match what the backend stores (it strips trailing whitespace).
  const key = expandedContent.trimEnd()
  // Compute seq BEFORE inserting so a re-save of an existing key still advances
  // its recency. Delete-then-reinsert isn't needed — eviction sorts on seq.
  const seq = nextStoreSeq(store)
  const old = store[key]
  const prior = old && Array.isArray(old.sendIds) ? old.sendIds : []
  const sendIds = sendId && !prior.includes(sendId) ? [...prior, sendId].slice(-STORE_SEND_IDS_CAP) : prior
  store[key] = {
    displayTxt,
    pastes,
    ...(files && files.length ? { files } : {}),
    savedAt: Date.now(),
    seq,
    ...(sendIds.length ? { sendIds } : {}),
  }
  writeStore(store)
}

/** Look up persisted paste tokenization by expanded content. Returns null if absent. */
export function readStoredPaste(expandedContent: string): StoredPaste | null {
  if (!expandedContent) return null
  const store = readStore()
  return store[expandedContent] ?? null
}

/** The stored paste for a row whose text matches AND whose `sendId` saved it. */
export function readStoredPasteForSend(expandedContent: string, sendId: unknown): StoredPaste | null {
  return storedPasteForSendLookup()(expandedContent, sendId)
}

/** `readStoredPasteForSend` over a single read of the side table, taken at the
 *  first lookup that needs it. For a caller that looks up many rows in one go
 *  and writes nothing between them: each read parses the whole stored blob. */
function storedPasteForSendLookup(): (expandedContent: string, sendId: unknown) => StoredPaste | null {
  let store: Store | undefined
  return (expandedContent, sendId) => {
    if (typeof sendId !== 'string' || !sendId || !expandedContent) return null
    store ??= readStore()
    const stored = store[expandedContent]
    return stored && Array.isArray(stored.sendIds) && stored.sendIds.includes(sendId) ? stored : null
  }
}
