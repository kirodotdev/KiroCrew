/**
 * The chat page's finished rows drawn from the chat's Crew API items, behind the
 * `crew_api_data` preview.
 *
 * The `/api` page stays the frame: its rows, their order, ids, times, variants and
 * every field an item does not carry come from it. This replaces only the drawn
 * content of finished rows the Crew API also serves:
 *
 * - an assistant speech row's `content`, matched by role and `ts` to a `message`
 *   item's `crew.ts`. A user row keeps its `/api` text;
 * - a tool call's `meta.input`, `meta.output`, `meta.tool_name`, `meta.mcp_server`
 *   and its `Refused:` reason, matched by the call's opening row (`ts` and
 *   `tool_call_id`) to an `mcp_call` item's `crew.ts` and `crew.tool_call_id`.
 *
 * A row with no unique match keeps its `/api` content, so no row is ever added,
 * removed or moved, and a row whose drawn fields already equal the item's stays the
 * same object.
 */
import { current, isDraft, weakMapMemoize } from '@reduxjs/toolkit'
import { PREVIEW_CREW_API_DATA, PREVIEW_FLAG_EVENT, readPreviewFlag, type PreviewFlagChange } from '../../utils/previewFlags'
import type { ChatState } from './state'
import { isLookPreviewFrame } from '../../utils/lookPreview'
import { toolRowKind, toolRowLead } from '../../lib/toolRowContract'
import { opensRunTurn } from '../../pages/chat/groupDisplayItems'
import { probeCrewChatId, readCrewChatItems, type CrewChatItem } from '../../api/chatCrewApi'
import type { ChatMessage } from '../../types'

/**
 * How long past the `/api` page the items read may take before the page is drawn
 * without it. This guards the page's first paint: the chat switch never waits longer
 * than this for the Crew API. A read that lands later is aborted and dropped, never
 * applied afterwards (a late patch would have to prove the row did not change
 * since, and a variant switch changes the shown text without a new turn).
 * shortcut: 300 ms is a proposal; upgrade once the real-gateway timing of one items
 * read on a large chat is known.
 */
export const CREW_ITEMS_GRACE_MS = 300

let previewGeneration = 0

/** The invalidation generation shared by pending reads and deferred frames. */
export function getCrewItemsPreviewGeneration(): number {
  return previewGeneration
}

/** The store observes the off event even while the chat page is unmounted. */
export function observeCrewItemsPreviewOff(clear: () => void): void {
  if (typeof window === 'undefined') return
  const invalidate = () => {
    previewGeneration++
    clear()
  }
  window.addEventListener(PREVIEW_FLAG_EVENT, event => {
    const detail = (event as CustomEvent<PreviewFlagChange>).detail
    if (detail?.key === PREVIEW_CREW_API_DATA && !detail.on) invalidate()
  })
  window.addEventListener('storage', event => {
    if (event.storageArea !== window.localStorage) return
    if (event.key === null || (event.key === PREVIEW_CREW_API_DATA && event.newValue !== '1')) invalidate()
  })
}

/** A started items read: `items` resolves to the items, or `null` on any refusal. */
export interface CrewItemsRead {
  generation: number
  items: Promise<CrewChatItem[] | null>
  abort: () => void
}

/** Start the probe and items read beside the `/api` page read, only for the preview. */
export function startCrewItemsRead(slot: string): CrewItemsRead | null {
  if (!readPreviewFlag(PREVIEW_CREW_API_DATA) || isLookPreviewFrame()) return null
  const generation = previewGeneration
  const ctl = new AbortController()
  const items = probeCrewChatId(slot).then(chatId =>
    chatId && !ctl.signal.aborted && generation === previewGeneration ? readCrewChatItems(slot, chatId, ctl.signal) : null,
  )
  return { generation, items, abort: () => ctl.abort() }
}

/** The read's items if they land within `ms`, else `null` with the read aborted. */
export function crewItemsWithin(read: CrewItemsRead, ms: number): Promise<CrewChatItem[] | null> {
  return new Promise(resolve => {
    const timer = setTimeout(() => { read.abort(); resolve(null) }, ms)
    void read.items.then(items => { clearTimeout(timer); resolve(items) })
  })
}

export type CrewItemsOverlay = Array<[source: ChatMessage, drawn: ChatMessage]>
export type CrewItemsResult = { items: CrewChatItem[]; generation: number }

/** Publish only display replacements, never write them into the transcript or slot cache. */
export function publishCrewItems(state: ChatState, result: CrewItemsResult | undefined, running: boolean): void {
  delete state.crewItemsOverlay
  if (!result?.items.length || result.generation !== previewGeneration || !readPreviewFlag(PREVIEW_CREW_API_DATA)) return
  const rows = state.messages.map(row => isDraft(row) ? current(row) : row)
  try {
    const drawn = drawFromItems(rows, result.items, running || state.slotRunning)
    state.crewItemsOverlay = drawn.flatMap((row, i) => row === rows[i] ? [] : [[rows[i], row]])
  } catch {
    // Malformed items must not prevent the /api page from landing.
  }
}

/** Reuse a patch only while its original row is still present. Live updates and
 * variant changes can replace the row without changing its server timestamp.
 * One array per (rows, overlay) pair, so the tool rows' indexes built from it
 * (selectToolRowIndex, selectEditRuns) are built once and hold the drawn rows. */
export const crewItemsRows = weakMapMemoize((rows: ChatMessage[], overlay: CrewItemsOverlay | undefined): ChatMessage[] => {
  if (!overlay?.length) return rows
  const patches = new Map(overlay)
  return rows.map(row => patches.get(row) ?? row)
})

const str = (v: unknown): string | null => (typeof v === 'string' && v ? v : null)
const meta = (row: ChatMessage): Record<string, unknown> =>
  row.meta && typeof row.meta === 'object' ? row.meta : {}
const key = (a: string, b: string): string => `${a}\n${b}`

/** Each key with how many times it appears. */
function tally(keys: Iterable<string>): Map<string, number> {
  const out = new Map<string, number>()
  for (const k of keys) out.set(k, (out.get(k) ?? 0) + 1)
  return out
}

/** The items whose key appears exactly once, by key. */
function uniqueItems(items: readonly CrewChatItem[], keyOf: (i: CrewChatItem) => string | null): Map<string, CrewChatItem> {
  const keyed = items.flatMap(i => { const k = keyOf(i); return k ? [[k, i] as const] : [] })
  const counts = tally(keyed.map(([k]) => k))
  return new Map(keyed.filter(([k]) => counts.get(k) === 1))
}

/** One tool call on the page: the rows of one `tool_call_id` within one turn. */
interface Call {
  id: string
  /** Row indexes, oldest first; `rows[0]` opens the call. */
  rows: number[]
}

/** The page's tool calls, the client twin of how `crew_api_chat_items._items` groups
 *  rows: a turn opener (`opensRunTurn`, the twin of `crew_timeline._opens_turn`)
 *  starts a fresh call map; an `Approved:` row never opens a call. */
function pageCalls(rows: readonly ChatMessage[]): Call[] {
  const calls: Call[] = []
  let open = new Map<string, Call>()
  rows.forEach((row, index) => {
    if (opensRunTurn(row)) open = new Map()
    if (row.role !== 'tool') return
    const kind = toolRowKind(row.content)
    const id = str(meta(row).tool_call_id)
    if (kind === null || !id) return
    const held = open.get(id)
    if (held) { held.rows.push(index); return }
    if (kind === 'approved') return
    const call = { id, rows: [index] }
    open.set(id, call)
    calls.push(call)
  })
  return calls
}

/** What every server redaction mark starts with (`[REDACTED: credential]` and the rest). */
const REDACTION_MARK = '[REDACTED'

/** The text to draw: the item's, unless `/api`'s differs and carries a redaction mark.
 *  The two reads run side by side, so the owner's redaction setting can change between
 *  them; the page never draws a text less redacted than `/api` sent it. */
function drawn(api: unknown, item: string): unknown {
  return typeof api === 'string' && api !== item && api.includes(REDACTION_MARK) ? api : item
}

/** `row` with `content` and `meta` fields set, or `row` itself when nothing differs. */
function patched(row: ChatMessage, content: string, fields: Record<string, string>): ChatMessage {
  const m = meta(row)
  // The row's blocked-link records (`meta.link_blocks`) were computed from the `/api`
  // text, so a row that has them keeps that text: a different text could hold a link
  // the records no longer match.
  const linked = Array.isArray(m.link_blocks) && m.link_blocks.length > 0
  const text = linked ? row.content : drawn(row.content, content)
  const next = Object.fromEntries(Object.entries(fields).map(([f, v]) => [f, drawn(m[f], v)]))
  const changed = Object.keys(next).filter(f => m[f] !== next[f])
  if (text === row.content && !changed.length) return row
  return { ...row, content: text as string, ...(changed.length ? { meta: { ...m, ...next } } : {}) }
}

/** What one matched call writes, per row index. */
function callPatch(rows: readonly ChatMessage[], call: Call, item: CrewChatItem): Map<number, { content?: string; fields: Record<string, string> }> {
  const out = new Map<number, { content?: string; fields: Record<string, string> }>()
  const at = (i: number) => {
    let p = out.get(i)
    if (!p) { p = { fields: {} }; out.set(i, p) }
    return p
  }
  const [opener] = call.rows
  const om = meta(rows[opener])
  // The server names a call from the opening row: `tool_name` and `mcp_server` when
  // the row has them, else the title and `builtin`. A row without the field keeps
  // going without it.
  if (str(om.tool_name) && typeof item.name === 'string') at(opener).fields.tool_name = item.name
  if (str(om.mcp_server) && typeof item.server_label === 'string') at(opener).fields.mcp_server = item.server_label
  // Arguments and output come from the opener and every later call row; a later
  // refused row changes only the error. The newest non-empty value wins, so it goes
  // back to the row it came from.
  const sources = call.rows.filter(i => i === opener || toolRowKind(rows[i].content) === 'call')
  const lastWith = (field: string) => sources.filter(i => str(meta(rows[i])[field])).pop()
  const inputAt = lastWith('input')
  if (inputAt !== undefined && typeof item.arguments === 'string') at(inputAt).fields.input = item.arguments
  const outputAt = lastWith('output')
  if (outputAt !== undefined && typeof item.output === 'string') at(outputAt).fields.output = item.output
  const refusedAt = call.rows.filter(i => toolRowKind(rows[i].content) === 'refused').pop()
  if (refusedAt !== undefined && typeof item.error === 'string') {
    at(refusedAt).content = toolRowLead(rows[refusedAt].content) + item.error
  }
  return out
}

/**
 * The page's rows with the drawn content of finished assistant and tool rows taken
 * from `items` (oldest first). Same length, same order, same row objects wherever
 * nothing changes. On a running page the rows from the last turn opener on keep
 * `/api` (they still move over the WebSocket).
 */
export function drawFromItems(rows: readonly ChatMessage[], items: readonly CrewChatItem[], running: boolean): ChatMessage[] {
  const out = rows.slice()
  // The running cut: with no opener on a running page, nothing is known finished.
  const cut = running ? rows.findLastIndex(opensRunTurn) : rows.length
  if (cut <= 0) return out

  // Messages: assistant rows by `ts`. A tie on either side keeps those rows on `/api`.
  const messages = uniqueItems(items, i => {
    const ts = str(i.crew?.ts)
    return i.type === 'message' && i.role === 'assistant' && ts ? ts : null
  })
  const rowTs = tally(rows.flatMap(r => (r.role === 'assistant' && str(r.ts) ? [r.ts as string] : [])))
  for (let i = 0; i < cut; i++) {
    const row = rows[i]
    const ts = str(row.ts)
    if (row.role !== 'assistant' || !ts || rowTs.get(ts) !== 1 || typeof row.content !== 'string') continue
    // A selected version with no `ts` of its own keeps the row's, so the item that
    // `ts` names can hold the text of the version selected before it.
    const { variants, variant_idx: shown } = row
    if (variants?.length && !str(variants[typeof shown === 'number' ? shown : variants.length - 1]?.ts)) continue
    const text = messages.get(ts)?.content?.[0]?.text
    if (typeof text === 'string') out[i] = patched(row, text, {})
  }

  // Tool calls: by the opening row's `ts` and the call id.
  const toolItems = items.filter(i => i.type === 'mcp_call')
  const itemKeys = new Set(toolItems.flatMap(i => {
    const ts = str(i.crew?.ts); const id = str(i.crew?.tool_call_id)
    return ts && id ? [key(ts, id)] : []
  }))
  const calls = uniqueItems(toolItems, i => {
    const ts = str(i.crew?.ts); const id = str(i.crew?.tool_call_id)
    return ts && id ? key(ts, id) : null
  })
  const all = pageCalls(rows)
  const callKey = (c: Call) => { const ts = str(rows[c.rows[0]].ts); return ts ? key(ts, c.id) : null }
  const pageKeys = tally(all.flatMap(c => { const k = callKey(c); return k ? [k] : [] }))
  // A later call with the same id that has no item means the client's turn split
  // may differ from the server's, so the earlier ones keep `/api` as well.
  const laterUnmatched = new Set<string>()
  for (let c = all.length - 1; c >= 0; c--) {
    const call = all[c]
    const k = callKey(call)
    const item = k && pageKeys.get(k) === 1 ? calls.get(k) : undefined
    const blocked = laterUnmatched.has(call.id)
    if (!item) laterUnmatched.add(call.id)
    if (!item || blocked || call.rows[call.rows.length - 1] >= cut) continue
    // A row inside the call that opens another item of the same id: the server
    // split the call where the client did not.
    const openerTs = str(rows[call.rows[0]].ts)
    const splits = call.rows.slice(1).some(i => {
      const ts = str(rows[i].ts)
      return ts !== null && ts !== openerTs && itemKeys.has(key(ts, call.id))
    })
    if (splits) continue
    for (const [i, p] of callPatch(rows, call, item)) {
      out[i] = patched(rows[i], p.content ?? rows[i].content, p.fields)
    }
  }
  return out
}
