/**
 * The newest prompt above each transcript page this window has read.
 *
 * The pinned-prompt banner shows the newest prompt the person typed above the
 * fold. A long session's newest page can hold none: a babysit loop writes
 * hundreds of nudge, tool and reply rows after one typed prompt. Every bounded
 * slot-detail read asks for that prompt (`prompt_above=1`, see
 * `api.chatSlotDetail`), and the read records the answer here by the page's
 * first row index (`next_before`).
 *
 * A transcript host reads it for the index its loaded rows start at (the chat
 * page's `slotOldestIndex`, a pane's cursor). Every value that cursor takes is
 * the `next_before` of a page read, also one kept from an earlier read, so an
 * exact lookup answers it and a page read later at another index cannot stand
 * in for it.
 *
 * Both caps evict least recently USED, and a read counts as a use: every record
 * notifies the readers, each reader looks its entry up again, and so an entry a
 * mounted host shows is never the oldest when the next record evicts.
 */
import { useSyncExternalStore } from 'react'
import type { ChatMessage } from '../types'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** The response field: the prompt's corpus index and its row, rendered as page rows are. */
export interface PromptAbove {
  index: number
  message: ChatMessage
}

/** Page starts remembered per slot, and slots remembered. */
const PAGES_PER_SLOT = 16
const SLOTS_MAX = 32

/** One recorded answer, with the order its read STARTED in (`nextPromptAboveRead`). */
interface Recorded { seq: number; entry: PromptAbove | null }

const bySlot = new Map<string, Map<number, Recorded>>()
/** Live row patches per slot, oldest first, each placed on the reads' sequence. */
const patchesBySlot = new Map<string, { seq: number; patch: RowPatch }[]>()
const PATCHES_KEPT = 32
const listeners = new Set<() => void>()
let readSeq = 0
/** The last sequence number issued before the last test reset. A read that started
 *  at or below it belongs to an earlier test and records nothing. */
let resetFloor = 0

/** A number for a read about to start. A read that started earlier and answers
 *  later cannot replace the answer of one that started after it. */
export function nextPromptAboveRead(): number {
  readSeq += 1
  return readSeq
}

function emit(): void {
  for (const l of listeners) l()
}

function parse(raw: unknown, pageStart: number): PromptAbove | null {
  if (!raw || typeof raw !== 'object') return null
  const { index, message } = raw as Partial<PromptAbove>
  if (typeof index !== 'number' || !Number.isInteger(index) || index < 0 || index >= pageStart) return null
  if (!message || typeof message !== 'object' || message.role !== 'user' || typeof message.content !== 'string') return null
  return { index, message }
}

/** Move `key` to the most recently used end of `map`. */
function touch<K, V>(map: Map<K, V>, key: K, value: V): void {
  map.delete(key)
  map.set(key, value)
}

/** Record a slot-detail response whose read started as `seq`. One without the
 *  field (a whole-history read, an older gateway) changes nothing. */
export function notePromptAbove(slot: string, page: { next_before?: unknown; prompt_above?: unknown } | null | undefined, seq: number): void {
  if (!page || !('prompt_above' in page) || seq <= resetFloor) return
  const start = page.next_before
  if (typeof start !== 'number' || !Number.isInteger(start) || start < 0) return
  let entry = parse(page.prompt_above, start)
  // A live patch that landed after this read started is newer than its answer.
  for (const p of patchesBySlot.get(slot) ?? []) if (p.seq > seq) entry = applyPatch(entry, p.patch)
  let pages = bySlot.get(slot)
  const held = pages?.get(start)
  if (held && held.seq > seq) return
  // The same answer again (every refresh re-reads it) keeps the held object, so
  // a reader's snapshot does not change and nothing re-renders.
  if (held && JSON.stringify(held.entry) === JSON.stringify(entry)) { held.seq = seq; return }
  if (!pages) pages = new Map()
  touch(bySlot, slot, pages)
  if (bySlot.size > SLOTS_MAX) bySlot.delete(bySlot.keys().next().value as string)
  touch(pages, start, { seq, entry })
  if (pages.size > PAGES_PER_SLOT) pages.delete(pages.keys().next().value as number)
  emit()
}

type RowPatch = { mid?: string; ts?: string; meta?: Record<string, unknown>; content?: string }

/** `entry` with `patch` applied when the patch names its row (by `mid`, else `ts`). */
function applyPatch(entry: PromptAbove | null, patch: RowPatch): PromptAbove | null {
  const message = entry?.message
  if (!entry || !message) return entry
  const hit = patch.mid ? message.meta?.mid === patch.mid : !!patch.ts && message.ts === patch.ts
  if (!hit) return entry
  return {
    index: entry.index,
    message: {
      ...message,
      ...(typeof patch.content === 'string' ? { content: patch.content } : {}),
      ...(patch.meta ? { meta: { ...message.meta, ...patch.meta } } : {}),
    },
  }
}

/** Apply a live row patch (`chat_message_update` keyed by `mid`, else `ts`) to
 *  every recorded prompt it names, as the store patches its loaded rows. A steer
 *  taken back that way stops being a prompt (`isPromptMessage`), so the banner
 *  drops it at once instead of after the next page read.
 *
 *  The patch takes a place on the reads' sequence and is kept, so an answer
 *  whose read started before it lands with the patch applied, even when the
 *  answer arrives after the patch or no entry existed yet. */
export function patchPromptAbove(slot: string, patch: RowPatch): void {
  const log = patchesBySlot.get(slot) ?? []
  log.push({ seq: nextPromptAboveRead(), patch })
  if (log.length > PATCHES_KEPT) log.shift()
  touch(patchesBySlot, slot, log)
  if (patchesBySlot.size > SLOTS_MAX) patchesBySlot.delete(patchesBySlot.keys().next().value as string)
  const pages = bySlot.get(slot)
  if (!pages) return
  let changed = false
  for (const held of pages.values()) {
    const next = applyPatch(held.entry, patch)
    if (next !== held.entry) { held.entry = next; changed = true }
  }
  if (changed) emit()
}

/** The newest prompt above the page that starts at `pageStart`, or null. A hit
 *  counts as a use for both caps. */
export function promptAboveFor(slot: string | null | undefined, pageStart: number | null | undefined): PromptAbove | null {
  if (!slot || typeof pageStart !== 'number' || pageStart <= 0) return null
  const pages = bySlot.get(slot)
  const held = pages?.get(pageStart)
  if (!pages || !held?.entry) return null
  touch(bySlot, slot, pages)
  touch(pages, pageStart, held)
  return held.entry
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** `promptAboveFor`, re-rendering when a read records a new answer. */
export function usePromptAbove(slot: string | null | undefined, pageStart: number | null | undefined): PromptAbove | null {
  return useSyncExternalStore(subscribe, () => promptAboveFor(slot, pageStart), () => null)
}

/** Tests only: forget every recorded page. The sequence keeps counting, so a read
 *  an earlier test started cannot outrank or land among the next test's reads. */
export function resetPromptAboveForTests(): void {
  bySlot.clear()
  patchesBySlot.clear()
  resetFloor = readSeq
}
registerModuleStateReset(resetPromptAboveForTests)
