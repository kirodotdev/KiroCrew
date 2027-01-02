/** The trust boundary of the chat state: everything here takes a value that
 *  arrived from the gateway (a WebSocket frame or an HTTP payload) and makes it
 *  safe to store. Prototype-pollution key guards, the slot-detail read and its
 *  normalization, queue-entry attachment lists and paste blocks, agent-authored workflow text
 *  and the oversize tool-payload clamp. No reducer lives here. */
import { api } from '../../api/client'
import type { ChatMessage, ToolPayloadCut } from '../../types'
import { readMessageQuote, type MessageQuote } from '../../chat-core/composer/messageQuote'
import { findTokenRanges, readStoredPasteForSend, type PasteBlock } from '../../utils/pasteTokens'
import { readRelay, type RelaySender } from '../../pages/chat/sessionRelay'
import type { KnowledgeEnvelopeMark } from '../../utils/knowledgeEnvelope'
import { secureRandomId } from '../../utils/secureId'
import { queueEntryAuthor } from '../../api/sharedCrewUi'
import type { PublicPrincipal } from '../../api/sharedCrew'
import { CREW_ITEMS_GRACE_MS, crewItemsWithin, startCrewItemsRead, type CrewItemsResult } from './crewApiItems'

const SKIP_ROLES = new Set(['chunk', 'done'])
export const filterMessages = (msgs: ChatMessage[]) => msgs.filter(m => !SKIP_ROLES.has(m.role))

/** The three keys that can pollute `Object.prototype` when used to index a
 *  plain-object map (`obj[key] = ...`). Slot ids, subagent ids, run ids, and
 *  session keys all flow in from WebSocket action payloads; a crafted payload
 *  carrying `__proto__` / `constructor` / `prototype` would otherwise mutate the
 *  shared prototype through the per-slot state maps in this slice. */
/** True if `key` would pollute the prototype chain if used to index a plain
 *  object. Every reducer that indexes a `Record<string, …>` state map by an
 *  externally-supplied key rejects such a key up front (early return) — an
 *  explicit guard the CodeQL prototype-pollution query recognizes as a barrier.
 *  It is the single fail-closed chokepoint; a dropped frame for a hostile key is
 *  the correct outcome (no legitimate slot/subagent/run id is `__proto__`).
 *  Written as explicit `===` comparisons (not a Set lookup) so static analysis
 *  can model it as a sanitizing guard. */
export const isUnsafeKey = (key: string): boolean =>
  key === '__proto__' || key === 'constructor' || key === 'prototype'

/** Defense-in-depth companion to the early-return guards: reroutes a poisoned
 *  key to an inert own-property so any write that slips past a guard still can't
 *  reach the prototype. Real keys pass through unchanged. */
export const safeKey = (key: string): string => (isUnsafeKey(key) ? `unsafe-key:${key}` : key)

/** Per-entry ceiling on a tool result, and on its input, held in the live
 *  tool log. The server caps either at 1 MB (`_redact_tool_field`), and the
 *  log keeps 100 entries per open pane until the next user message — which in
 *  an autonomous or monitor-loop session can be hours away. Uncapped, that is
 *  ~100 MB of multi-hundred-KB strings per pane, and V8 parks strings that
 *  size in large-object space, the region a long-lived renderer exhausts
 *  first. Above the ceiling the head and tail are kept around a marker: the
 *  head carries the command echo, the tail the exit status or error, and the
 *  middle is the bulk. The full result stays on the server and is served on
 *  reload via the tool message's `meta.output`, so this trims only the live
 *  copy. */
export const TOOL_OUTPUT_MAX_CHARS = 64_000
const TOOL_OUTPUT_HEAD_CHARS = 48_000
const TOOL_OUTPUT_TAIL_CHARS = 12_000
const TOOL_OUTPUT_SNAP_WINDOW = 2_000

/** Clamp a tool result to `TOOL_OUTPUT_MAX_CHARS`, keeping head + tail.
 *
 *  Each cut snaps to a line break within `TOOL_OUTPUT_SNAP_WINDOW` of its raw
 *  offset so neither side of the seam starts with a short mid-line fragment.
 *  A cut without a nearby usable line break keeps its raw offset, preserving
 *  the intended head and tail budgets.
 *
 *  Returns the clamped `text` plus a structural `cut` — the seam offset and the
 *  exact number of characters elided — or `cut: null` when nothing was
 *  removed. The marker the user reads is NOT part of `text`: it is a locale
 *  string, and a reducer that baked it in would freeze it in the language
 *  active when the result arrived. `ToolDetails` renders it at the seam at
 *  view time instead. */
export function clampToolOutput(output: string): { text: string; cut: ToolPayloadCut | null } {
  if (output.length <= TOOL_OUTPUT_MAX_CHARS) return { text: output, cut: null }
  const headCut = output.lastIndexOf('\n', TOOL_OUTPUT_HEAD_CHARS)
  const headEnd = headCut >= TOOL_OUTPUT_HEAD_CHARS - TOOL_OUTPUT_SNAP_WINDOW
    ? headCut
    : TOOL_OUTPUT_HEAD_CHARS
  const rawTailStart = output.length - TOOL_OUTPUT_TAIL_CHARS
  let tailStart = rawTailStart
  if (output[rawTailStart - 1] !== '\n') {
    const tailCut = output.indexOf('\n', rawTailStart)
    if (
      tailCut >= 0
      && tailCut < rawTailStart + TOOL_OUTPUT_SNAP_WINDOW
      && tailCut + 1 < output.length
    ) tailStart = tailCut + 1
  }
  const parts = [
    output.slice(0, headEnd),
    '\n',
    output.slice(tailStart),
  ]
  // V8's multi-part Array#join path copies the characters into a fresh
  // sequential string instead of retaining the sliced parents through a cons.
  return { text: parts.join(''), cut: { at: headEnd + 1, count: tailStart - headEnd } }
}

/** The attachment lists a queue entry carries, as the server echoes them on
 *  the slot-detail `queue[]` item and the `queue_push` frame (the same `meta`
 *  the `queue_pop` frame already uses). `files` is the
 *  ORDERED non-image list an `[attached_file N]` marker indexes (`files[N-1]`),
 *  `dirs` the folder list `[attached_dir N]` indexes. */
export type QueueEntryAttachments = { files?: string[]; dirs?: string[] }

/** Reduce a wire `meta` to its attachment lists. Only a non-empty list of
 *  strings is kept: the lists are indexed by marker number, so a malformed
 *  entry would shift every later marker onto the wrong path. Returns `{}` for
 *  anything else, which is what an entry without attachments carries. */
/** The whole-message quote a queue entry carries (`meta.quote`, bounded by
 *  the gateway's `quote_meta`), re-validated here like the attachment lists:
 *  a cancel on THIS tab restores it as a staged card even when the send
 *  happened on another tab or before a reload. */
export function queueEntryQuote(meta: unknown): { quote?: MessageQuote } {
  const q = readMessageQuote(meta && typeof meta === 'object' ? (meta as Record<string, unknown>) : undefined)
  return q ? { quote: q } : {}
}

/** A scripted send's short display label (`meta.banner`), bounded like the server's cap. */
export function queueEntryBanner(meta: unknown): { banner?: string } {
  const b = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).banner : undefined
  // Code points, as the server's `len` counts them; `.length` counts UTF-16 units.
  return typeof b === 'string' && b.trim() && [...b].length <= 500 ? { banner: b } : {}
}

/** The gateway-set cross-session sender (`meta.relay`) of a queued peer send,
 *  validated the way the transcript reads it, so the `queue_pop` rebuild draws
 *  the same incoming card a reload does. */
export function queueEntryRelay(meta: unknown): { relay?: RelaySender } {
  const relay = readRelay(meta && typeof meta === 'object' ? (meta as ChatMessage['meta']) : undefined)
  return relay ? { relay } : {}
}

/** The gateway's mark on a workflow marker's row (`meta.kas_marker`), so the
 *  `queue_pop` rebuild draws the same workflow notice a reload does. */
export function queueEntryKasMarker(meta: unknown): { kas_marker?: true } {
  return meta && typeof meta === 'object' && (meta as Record<string, unknown>).kas_marker === true ? { kas_marker: true } : {}
}

/** The send's knowledge envelope mark (`meta.knowledgeEnvelope`, bounded by the
 *  gateway's `knowledge_meta`), so the queue card hides exactly that envelope
 *  (`knowledgeEnvelopeEnd` checks it against the entry's text). */
export function queueEntryKnowledgeEnvelope(meta: unknown): { knowledgeEnvelope?: KnowledgeEnvelopeMark } {
  const e = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).knowledgeEnvelope as Partial<KnowledgeEnvelopeMark> | undefined : undefined
  return e && typeof e === 'object' && Number.isInteger(e.len) && typeof e.hash === 'string' ? { knowledgeEnvelope: { len: e.len as number, hash: e.hash } } : {}
}

/** The steer's decision receipt (`meta.decisions_strip`) a `queue_pop` frame
 *  carries when the drained entry supersedes a requeued steer row: that row is
 *  about to be hidden, so the rebuilt row must draw the receipt instead.
 *  Copied only as a plain object; `readSteerRecord` validates it at render. */
export function queueEntryDecisionStrip(meta: unknown): { decisions_strip?: Record<string, unknown> } {
  const strip = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).decisions_strip : undefined
  return strip && typeof strip === 'object' && !Array.isArray(strip) ? { decisions_strip: strip as Record<string, unknown> } : {}
}

/** Display correlation only; no other queue metadata grants client authority. */
export function queueEntrySendId(meta: unknown): { sendId?: string } {
  const id = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).sendId : undefined
  return typeof id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(id) ? { sendId: id } : {}
}

/** The decision card a queue entry answers, so its row is known as the gateway's words
 *  (`answersDecisionCard`), and that card as it was answered, so the row is drawn as the card
 *  from the moment it waits (`answeredFaceOf` checks it). */
export function queueEntryDecisionCard(meta: unknown): { decisionCardId?: string; decisionCardFace?: object } {
  const { decisionCardId: id, decisionCardFace: face } = (meta && typeof meta === 'object' ? meta : {}) as Record<string, unknown>
  if (typeof id !== 'string' || !id) return {}
  return { decisionCardId: id, ...(face && typeof face === 'object' ? { decisionCardFace: face } : {}) }
}

/** The paste blocks behind a queue entry's text, when THIS browser sent it.
 *  The entry holds the wire text, in which every `[ Paste #N ]` token is
 *  already expanded, and the gateway carries no blocks on it (it stores
 *  `meta.pastes` on no row). Only the entry whose `sendId` saved the record
 *  reads it, so an injected message with the same text does not. The sending tab recorded the send in the paste
 *  side table under that wire text (`saveStoredPaste`), which is the source
 *  the sent bubble re-collapses from on a reload (`mergePreservedPastes`), so
 *  the queue card and the bubble it becomes agree. Another browser, or an
 *  evicted entry, finds nothing and the card shows the text as sent. No
 *  length gate ahead of the read: the text here is trimmed, and a paste that
 *  was collapsed at exactly the threshold with trailing whitespace lies under
 *  it once trimmed. */
export function queueEntryPastes(content: string, sendId: string | undefined): { pastes?: PasteBlock[] } {
  if (!content) return {}
  const stored = readStoredPasteForSend(content.trimEnd(), sendId)
  if (!stored || !Array.isArray(stored.pastes) || !stored.pastes.length) return {}
  // In TOKEN ORDER, read off the display text the record keeps: the order the
  // bodies stand in the wire, which is what lets the card fold them back to
  // the right tokens (`foldPastesInOrder`) when one body is a prefix of
  // another's. A block with no token in the display was not live on the
  // send and is dropped; a record whose display holds no token at all keeps
  // the blocks as recorded.
  const ordered = findTokenRanges(typeof stored.displayTxt === 'string' ? stored.displayTxt : '', stored.pastes)
    .sort((a, b) => a.start - b.start)
    .map(r => r.block)
  return { pastes: ordered.length ? ordered : stored.pastes }
}

export function queueEntryAttachments(meta: unknown): QueueEntryAttachments {
  const out: QueueEntryAttachments = {}
  if (!meta || typeof meta !== 'object') return out
  for (const key of ['files', 'dirs'] as const) {
    const raw = (meta as Record<string, unknown>)[key]
    if (Array.isArray(raw) && raw.length && raw.every((p) => typeof p === 'string' && p)) out[key] = [...raw] as string[]
  }
  return out
}

/** One queued-message entry as normalized by `fetchSlotDetail` from the backend
 *  slot-detail `queue` field. */
export type SlotQueueItem = { sendId?: string; content: string; queueId: string; ts: string; kind?: string; appLabel?: string; webhookLabel?: string; decisionCardId?: string; decisionCardFace?: object; automationSteer?: true; quote?: MessageQuote; banner?: string; restored?: boolean; held?: boolean; written?: boolean; withdrawable?: boolean; durable?: false; knowledgeEnvelope?: KnowledgeEnvelopeMark; author?: PublicPrincipal; editRev?: number } & QueueEntryAttachments

/** Coerce one workflow wire field to the string `WorkflowRunProgress` declares.
 *
 *  Every text field on a run is AGENT-AUTHORED: a workflow script calls
 *  `ctx.phase(123)` or logs a dict, and that value rides the event stream and the
 *  runs API unchanged. The rendering path slices these (`(run.phase || '').slice`)
 *  so a number reaching the store throws inside render — the chat goes blank, not
 *  just this row. The type annotations claimed `string` without anything enforcing
 *  it, so this is the enforcement, applied at BOTH writers into the slice (the
 *  live `sseWorkflowEvent` and the `reconcileWorkflowRuns` read) rather than at one
 *  of them: the two paths carry the same values and a guard on only the newer one
 *  leaves the same crash reachable through the older.
 *
 *  A non-string is dropped rather than stringified: `String({})` renders
 *  "[object Object]" in the chat, which is worse than the field being absent. */
export const workflowText = (value: unknown): string => (typeof value === 'string' ? value : '')

export async function fetchSlotDetail(key: string, limit?: number, opts?: { crewApi?: boolean; identity?: string; signal?: AbortSignal }): Promise<
  ReturnType<typeof normalizeSlotDetail> & { readStartedAt: number; crewItems?: CrewItemsResult }
> {
  // A limit takes the handler's most-recent-N slice. `undefined` is the
  // handler's read-everything shape; none of `refreshSlot`, `switchSlot` and
  // `warmSlotCache` take it -- a window that misses the rows they hold is
  // extended by `walkWindowBackTo`, one bounded page at a time. A bounded read
  // echoes the slot's cursor (`api.chatSlotDetail`), so a refresh that missed
  // nothing gets a 304 or the one re-sent last row. Omit the arg when
  // unbounded to keep the one-arg shape.
  // A tool-log entry made after this instant is a call the page may not
  // describe (see `settleToolLogFromRows`).
  const readStartedAt = Date.now()
  // Only switches and active refreshes read items, and only with the preview on.
  const read = opts?.crewApi ? startCrewItemsRead(key) : null
  let d: Awaited<ReturnType<typeof api.chatSlotDetail>>
  try {
    d = await (limit === undefined ? api.chatSlotDetail(key) : opts?.identity ? api.chatSlotDetail(key, limit, undefined, opts.signal, opts.identity) : opts?.signal ? api.chatSlotDetail(key, limit, undefined, opts.signal) : api.chatSlotDetail(key, limit))
  } catch (err) {
    read?.abort()
    throw err
  }
  const page = { ...normalizeSlotDetail(key, d, limit !== undefined), readStartedAt }
  if (!read) return page
  // Carry items beside the raw page so a history walk can splice raw rows first.
  const items = await crewItemsWithin(read, CREW_ITEMS_GRACE_MS)
  return items ? { ...page, crewItems: { items, generation: read.generation } } : page
}

/** One slot-detail response in the store's shape. Shared by `fetchSlotDetail`
 *  and the coverage walk, so a walked page reports its run state, queue and
 *  context meter exactly as a first page does. */
export function normalizeSlotDetail(key: string, d: Awaited<ReturnType<Response['json']>>, boundedRead: boolean) {
  return { key, boundedRead, nextBefore: d.next_before || 0, messages: filterMessages(d.messages || []), running: d.running || false, turn: d.turn, turn_gen: d.turn_gen, stopping: d.stopping || false, hasMore: d.has_more || false, total: d.total || 0, queue: normalizeQueueEntries(d.queue), context: d.context_pct != null ? { pct: d.context_pct, used: d.context_used_tokens ?? undefined, window: d.context_window_tokens ?? undefined } : undefined }
}

/** A slot-detail `queue` field in the store's entry shape. Shared by
 *  `normalizeSlotDetail` and the app-SDK `ChatEmbed`, which reads the same
 *  payload without the store, so both surfaces see one entry shape. */
export function normalizeQueueEntries(raw: unknown): SlotQueueItem[] {
  type QueueItem = string | { content: string; id: string; meta?: unknown; editRev?: unknown }
  return ((Array.isArray(raw) ? raw : []) as QueueItem[]).map((q: QueueItem) => typeof q === 'string' ? { content: q, queueId: secureRandomId(), ts: new Date().toISOString() } : { content: q.content, queueId: q.id, ts: new Date().toISOString(), ...(typeof (q.meta as Record<string, unknown> | undefined)?.kind === 'string' ? { kind: (q.meta as Record<string, unknown>).kind as string } : {}), ...(typeof (q.meta as Record<string, unknown> | undefined)?.appLabel === 'string' ? { appLabel: (q.meta as Record<string, unknown>).appLabel as string } : {}), ...(typeof (q.meta as Record<string, unknown> | undefined)?.webhookLabel === 'string' ? { webhookLabel: (q.meta as Record<string, unknown>).webhookLabel as string } : {}), ...queueEntryDecisionCard(q.meta), ...((q.meta as Record<string, unknown> | undefined)?.automationSteer === true ? { automationSteer: true as const } : {}), ...((q.meta as Record<string, unknown> | undefined)?.restored === true ? { restored: true as const } : {}), ...((q.meta as Record<string, unknown> | undefined)?.held === true ? { held: true as const } : {}), ...((q.meta as Record<string, unknown> | undefined)?.written === true ? { written: true as const } : {}), ...((q.meta as Record<string, unknown> | undefined)?.withdrawable === true ? { withdrawable: true as const } : {}), ...((q.meta as Record<string, unknown> | undefined)?.durable === false ? { durable: false as const } : {}), ...queueEntryAttachments(q.meta), ...queueEntryQuote(q.meta), ...queueEntryBanner(q.meta), ...queueEntrySendId(q.meta), ...queueEntryKnowledgeEnvelope(q.meta), ...queueEntryAuthor(q.meta), ...(Number.isInteger(q.editRev) ? { editRev: q.editRev as number } : {}) })
}
