/**
 * ↑/↓ prompt-history browsing for the composer, as pure functions shared by
 * the textarea and Lexical composers.
 *
 * The list of sent prompts can change while the user is browsing it: an
 * optimistic bubble is replaced by the server echo, older history is loaded
 * in front of it, a queued message is sent after it. A plain array index
 * would then point at a different prompt, so the browse position is a
 * cursor that names its entry (message id where one exists, plus the text or
 * the position among entries sharing that id, since ids are not unique) and is
 * resolved against the CURRENT list on every step.
 *
 * Browsing ends as soon as the composer text stops equalling the recalled
 * entry (the user edited it, or the send pipeline cleared it). The draft
 * saved when browsing started is carried by the cursor, so it stays
 * restorable for as long as browsing lasts.
 */

import type { ChatMessage } from '../types'
import type { PasteBlock } from '../utils/pasteTokens'
import { answersDecisionCard } from '../utils/decisionCardAnswer'
import { isKasMarkerRow } from '../utils/kasMarkerRow'
import { rowSendIds } from '../utils/rowSendIds'

/** One sent prompt; `id` is absent when the message carried no usable id.
 *  `pastes` are the blocks behind its `[ Paste #N ]` tokens. */
export type PromptHistoryItem = { text: string; id?: string; pastes?: PasteBlock[] }

export interface PromptHistoryCursor {
  /** Id of the recalled entry, when the list carried one. */
  id?: string
  /** Text the composer was set to by the last step. */
  text: string
  /** Entries with the same text newer than the recalled one. */
  newerSameText: number
  /**
   * Entries with the same id OLDER than the recalled one; ids are not unique.
   * Counted from the oldest because a run sharing one id grows at its newest
   * end (queued prompts drained after a rehydration share one timestamp), so
   * an append never shifts this count.
   */
  olderSameId: number
  /** Distance from the newest entry at the last step; the fallback anchor. */
  fromEnd: number
  /** Composer text saved when browsing started, restored past the newest. */
  draft: string
  /** The draft's paste blocks, restored with it. */
  draftPastes?: PasteBlock[]
}

export interface PromptHistoryStep {
  /** Cursor after the step; `null` means browsing ended (draft restored). */
  cursor: PromptHistoryCursor | null
  /** Text to put in the composer. */
  text: string
  /** The entry's paste blocks, installed with `text` so its tokens still expand. */
  pastes?: PasteBlock[]
  /** A replay sets this when at least one of its keys writes the composer. */
  writes?: boolean
}

function promptHistoryText(item: PromptHistoryItem): string {
  return item.text
}

function promptHistoryId(item: PromptHistoryItem): string | undefined {
  return item.id || undefined
}

/**
 * The cursor while the composer still shows its recalled entry, else `null`.
 * Call before every step so an edited recall is never replaced by another
 * history entry.
 */
export function livePromptHistoryCursor(
  cursor: PromptHistoryCursor | null,
  composerText: string,
): PromptHistoryCursor | null {
  return cursor && cursor.text === composerText ? cursor : null
}

/**
 * Whether ↑/↓ at a collapsed caret `at` in `text` is a history step rather
 * than caret movement, readline's `up-line-or-history` /
 * `down-line-or-history`. A recall leaves the caret at the end of the
 * recalled prompt, so while browsing ↑ steps older from anywhere on the first
 * line and ↓ steps newer from anywhere on the last; on any other line the key
 * moves the caret. Outside browsing ↓ never recalls, and ↑ recalls only from
 * an empty composer: a draft (typed text or a paste chip, whose token is in
 * the text) is never replaced, so ↑ past its first line stays put instead of
 * landing in history, and the draft's paste blocks are never dropped.
 */
export function promptHistoryKeyEngages(
  direction: 'older' | 'newer',
  text: string,
  at: number,
  browsing: boolean,
): boolean {
  if (direction === 'newer') return browsing && !text.slice(at).includes('\n')
  if (text === '') return true
  return browsing && !text.slice(0, at).includes('\n')
}

/**
 * Index of the cursor's entry in `items`: by id first, then by text and its
 * position among identical entries, then by distance from the newest entry.
 * Returns -1 only for an empty list.
 */
function resolvePromptHistoryCursor(
  items: readonly PromptHistoryItem[],
  cursor: PromptHistoryCursor,
): number {
  if (!items.length) return -1
  if (cursor.id) {
    // Ids are not unique. A `ts:` id is minted from the row timestamp, and a
    // slot rehydration stamps one timestamp onto every queued row it restores,
    // so a whole run of prompts can share an id. Among the rows carrying the
    // cursor's id, a text that matches exactly one of them names it; otherwise
    // fall back to its recorded position among that id's rows, counted from
    // the oldest so rows appended to the run do not move it.
    let sameId = 0
    let byPosition = -1
    let textMatches = 0
    let byText = -1
    for (let i = 0; i < items.length; i++) {
      if (promptHistoryId(items[i]) !== cursor.id) continue
      if (promptHistoryText(items[i]) === cursor.text) {
        textMatches++
        byText = i
      }
      if (sameId === cursor.olderSameId) byPosition = i
      sameId++
    }
    if (textMatches === 1) return byText
    if (byPosition !== -1) return byPosition
  }
  let sameText = 0
  for (let i = items.length - 1; i >= 0; i--) {
    if (promptHistoryText(items[i]) !== cursor.text) continue
    if (sameText === cursor.newerSameText) return i
    sameText++
  }
  return Math.min(items.length - 1, Math.max(0, items.length - 1 - cursor.fromEnd))
}

function cursorAt(items: readonly PromptHistoryItem[], index: number, draft: string, draftPastes?: PasteBlock[]): PromptHistoryCursor {
  const text = promptHistoryText(items[index])
  const id = promptHistoryId(items[index])
  let newerSameText = 0
  for (let i = index + 1; i < items.length; i++) {
    if (promptHistoryText(items[i]) === text) newerSameText++
  }
  let olderSameId = 0
  if (id !== undefined) {
    for (let i = 0; i < index; i++) {
      if (promptHistoryId(items[i]) === id) olderSameId++
    }
  }
  return { id, text, newerSameText, olderSameId, fromEnd: items.length - 1 - index, draft, draftPastes }
}

function stepTo(items: readonly PromptHistoryItem[], index: number, draft: string, draftPastes?: PasteBlock[]): PromptHistoryStep {
  const cursor = cursorAt(items, index, draft, draftPastes)
  return { cursor, text: cursor.text, pastes: items[index].pastes }
}

/**
 * One ↑ (`older`) or ↓ (`newer`) step. `cursor` must already have been
 * passed through `livePromptHistoryCursor`. Returns `null` when the step is
 * not a history step (empty list, or ↓ while not browsing) and the key should
 * keep its native caret movement. ↑ on the oldest entry stays there.
 * `composerPastes` are the composer's blocks, kept with the draft.
 */
export function stepPromptHistory(
  items: readonly PromptHistoryItem[],
  cursor: PromptHistoryCursor | null,
  direction: 'older' | 'newer',
  composerText: string,
  composerPastes?: PasteBlock[],
): PromptHistoryStep | null {
  if (!items.length) return null
  if (!cursor) {
    if (direction === 'newer') return null
    return stepTo(items, items.length - 1, composerText, composerPastes)
  }
  const index = resolvePromptHistoryCursor(items, cursor)
  if (direction === 'older') return stepTo(items, Math.max(0, index - 1), cursor.draft, cursor.draftPastes)
  if (index < items.length - 1) return stepTo(items, index + 1, cursor.draft, cursor.draftPastes)
  return { cursor: null, text: cursor.draft, pastes: cursor.draftPastes }
}

/**
 * Whether ↑ from `cursor` (`null`: not browsing) finds no older entry in
 * `items`. The read of the chat's server prompts puts the older ones in front
 * of the loaded rows' prompts, so this is the ↑ that waits for that read.
 */
export function promptHistoryAtOldest(items: readonly PromptHistoryItem[], cursor: PromptHistoryCursor | null): boolean {
  return !items.length || (cursor !== null && resolvePromptHistoryCursor(items, cursor) === 0)
}

/**
 * Several ↑/↓ steps in a row, as keys pressed one after another take them.
 * Each key is tested at the caret the person left (`caret`, collapsed, when
 * the first key was pressed). A step that writes the composer leaves the
 * caret at the end of the prompt; a step that leaves the text unchanged
 * leaves the caret there. A key that would move the caret ends the walk. A ↓
 * outside browsing moves nothing there, so the walk passes over it. `null`
 * when no key steps.
 */
export function replayPromptHistory(
  items: readonly PromptHistoryItem[],
  cursor: PromptHistoryCursor | null,
  keys: readonly ('older' | 'newer')[],
  composerText: string,
  caret: number,
  composerPastes?: PasteBlock[],
): PromptHistoryStep | null {
  let last: PromptHistoryStep | null = null
  let at = cursor
  let text = composerText
  let pastes = composerPastes
  let caretAt = caret
  let writes = false
  for (const [i, direction] of keys.entries()) {
    if (i > 0 && !promptHistoryKeyEngages(direction, text, caretAt, at !== null)) {
      if (direction === 'newer' && at === null) continue
      break
    }
    const step = stepPromptHistory(items, at, direction, text, pastes)
    if (!step) break
    // The same rule both composers' `applyRecall` use to write the step.
    const stepWrites = step.cursor === null || step.text !== text || at === null
    if (stepWrites) {
      caretAt = step.text.length
      pastes = step.pastes
      writes = true
    }
    last = step
    at = step.cursor
    text = step.text
  }
  return last ? { ...last, pastes, writes } : null
}

function metaId(message: ChatMessage): string | undefined {
  // `sendId` is minted by the client before the optimistic bubble exists and
  // the server keeps it on the row it echoes, so it names the same prompt on
  // both sides of that swap. `meta.clientTs` is the reducer-minted identity of
  // a row that arrived without a server `ts` (a linked-channel prompt, for
  // one); it never changes once set, so it outranks a `mid` that may arrive
  // later. `mid` is the server id for rows sent elsewhere. Otherwise, `ts` is
  // stable across history prepends and appends. An echo swap that rewrites
  // `ts` also adds `mid`, so text fallback still handles it.
  const sendId = message.meta?.sendId
  if (typeof sendId === 'string' && sendId) return sendId
  const clientTs = message.meta?.clientTs
  if (typeof clientTs === 'string' && clientTs) {
    // Some paths copy `ts` into `clientTs`; keep that row's id identical to
    // the `ts:` form it had before the copy so the cursor does not lose it.
    return clientTs === message.ts ? `ts:${clientTs}` : clientTs
  }
  const mid = message.meta?.mid
  if (typeof mid === 'string' && mid) return mid
  if (typeof message.ts === 'string' && message.ts) return `ts:${message.ts}`
  return undefined
}

/**
 * The user's sent prompts, oldest first, with consecutive identical prompts
 * collapsed into one entry (the oldest of the run keeps its id).
 */
export function promptHistoryFromMessages(messages: readonly ChatMessage[]): PromptHistoryItem[] {
  const out: PromptHistoryItem[] = []
  for (const m of messages) {
    if (m.role !== 'user' || answersDecisionCard(m.meta) || isKasMarkerRow(m)) continue
    const text = m.rawText ?? m.content
    if (!text || text === out[out.length - 1]?.text) continue
    const id = metaId(m)
    const pastes = m.meta?.pastes
    const blocks = Array.isArray(pastes) && pastes.length ? { pastes: pastes as PasteBlock[] } : {}
    out.push({ text, ...(id ? { id } : {}), ...blocks })
  }
  return out
}

/**
 * `promptHistoryFromMessages`, plus every prompt this tab submitted whose
 * `sendId` no row carries and that is newer than every send still on a row:
 * a send whose bubble left the transcript (a refresh dropped the optimistic
 * row) or never reached it. Those go at the newest end, so the first ↑
 * returns the prompt that just vanished. Presence is
 * decided by `sendId` alone (the server keeps it on the row it persists), not
 * by text, because the persisted row is often spelled differently.
 * `rowPrompts` is `promptHistoryFromMessages(messages)`, for a caller that
 * already has it.
 */
export function promptHistoryWithAttempts(
  messages: readonly ChatMessage[],
  attempts: readonly { text: string; sendId: string; pastes?: PasteBlock[] }[],
  rowPrompts: readonly PromptHistoryItem[] = promptHistoryFromMessages(messages),
): PromptHistoryItem[] {
  const out = [...rowPrompts]
  if (!attempts.length) return out
  const onRows = new Set<string>()
  // A merged queued row stands for every send in its `sendIds`.
  for (const m of messages) for (const id of rowSendIds(m.meta)) onRows.add(id)
  // Only sends AFTER the newest one still on a row can be lost ones. An older
  // record without a row was either followed by a send the user made since
  // (a lost prompt recalled and resent, or simply moved past), or its row is
  // just above the loaded window; offering it at the newest end would put a
  // stale prompt ahead of the user's last one.
  let start = 0
  for (let i = attempts.length - 1; i >= 0; i--) {
    if (onRows.has(attempts[i].sendId)) { start = i + 1; break }
  }
  for (const a of attempts.slice(start)) {
    if (!a.text || a.text === out[out.length - 1]?.text) continue
    out.push({ text: a.text, id: a.sendId, ...(a.pastes ? { pastes: a.pastes } : {}) })
  }
  return out
}

/**
 * `history`, preceded by the entries of the chat's last prompts read from the
 * server (`tail`, oldest first) that are older than every loaded prompt.
 * `rowPrompts` is `promptHistoryFromMessages` of the loaded rows.
 *
 * When the tail holds a row prompt by id, the first such row anchors the cut:
 * the row prompts before it stand for the same number of tail entries before
 * its tail entry, whatever ids they carry (a row re-stamped with `clientTs`
 * while the server entry carries its `mid`). When it holds none by id, the
 * row prompts are newer than the read, re-stamped, or the tail has no ids:
 * the longest run at the end of the tail that equals, by text, the run the
 * row prompts start with is dropped. Text matches nowhere else, so a sent
 * prompt repeating an older one never cuts the tail.
 *
 * With no prompt on a loaded row, `tail` comes first and `history` adds only
 * the entries whose id `tail` lacks.
 */
export function withPromptTail(
  tail: readonly PromptHistoryItem[],
  rowPrompts: readonly PromptHistoryItem[],
  history: PromptHistoryItem[],
): PromptHistoryItem[] {
  if (!tail.length) return history
  const tailIds = new Set(tail.map(promptHistoryId).filter(Boolean))
  if (!rowPrompts.length) {
    return [...tail, ...history.filter(item => !tailIds.has(promptHistoryId(item)))]
  }
  const firstHeld = rowPrompts.findIndex(item => tailIds.has(promptHistoryId(item)))
  let cut: number
  if (firstHeld !== -1) {
    const anchor = tail.findIndex(item => promptHistoryId(item) === promptHistoryId(rowPrompts[firstHeld]))
    cut = anchor - firstHeld
  } else {
    let overlap = Math.min(tail.length, rowPrompts.length)
    while (overlap > 0 && !sameTexts(tail.slice(tail.length - overlap), rowPrompts.slice(0, overlap))) overlap--
    cut = tail.length - overlap
  }
  if (cut <= 0) return history
  return [...tail.slice(0, cut), ...history]
}

function sameTexts(a: readonly PromptHistoryItem[], b: readonly PromptHistoryItem[]): boolean {
  return a.every((item, i) => promptHistoryText(item) === promptHistoryText(b[i]))
}

/** Element-wise equality of two prompt-history lists (text and id). The paste
 *  blocks need no comparison: a token's text carries its block's id. */
export function samePromptHistory(
  a: readonly PromptHistoryItem[],
  b: readonly PromptHistoryItem[],
): boolean {
  return a.length === b.length && a.every((item, i) =>
    promptHistoryText(item) === promptHistoryText(b[i]) && promptHistoryId(item) === promptHistoryId(b[i]))
}
