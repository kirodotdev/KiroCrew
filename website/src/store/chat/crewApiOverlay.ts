/**
 * The chat page's check of a chat's turns against the Crew API, behind the
 * `crew_api_data` preview.
 *
 * The check never delays the page and never changes it: the chat switch returns
 * the `/api` page as soon as it arrives, and the check runs when the items land.
 * It runs only on a chat with no running turn; the next switch after the turn ends
 * checks that chat. The `/api` page stays the page: its row list, order, ids,
 * times, meta and every row the Crew API has no item for (notices, cards, queue
 * rows, variants) come from it as before. The Crew API items have no row id, no
 * time and no tool call id, and their ids are keyed hashes the browser cannot
 * compute, so no key puts an item next to a row. This lines the items up with the
 * rows by position instead, checked by kind, role and tool name, and compares each
 * field the item carries:
 *
 * - every field equal: the row is lined up (and counted);
 * - a field differs: counted `text` or `tool`;
 * - the kinds, roles or tool names do not line up: counted `structure`.
 *
 * What this proves is that the Crew API returns the same content on the owner's
 * real chats; the counters name every gap.
 */
import { PREVIEW_CREW_API_DATA, readPreviewFlag } from '../../utils/previewFlags'
import { isLookPreviewFrame } from '../../utils/lookPreview'
import { stripToolRowLead, toolRowKind } from '../../lib/toolRowContract'
import { opensRunTurn } from '../../pages/chat/groupDisplayItems'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import {
  knownCrewChatId, probeCrewChatId, readCrewChatItems,
  type CrewChatItem, type CrewChatItemsPage,
} from '../../api/client/chatCrewApi'
import type { ChatMessage } from '../../types'

/** Why a row or a page stayed on `/api`, and how many rows lined up. */
export interface CrewApiOverlayCounters {
  /** Pages lined up (the line-up ran to the end). */
  pages: number
  /** Rows whose every compared field was equal. */
  rows: number
  /** Message rows whose text differs from the item's. */
  text: number
  /** Tool calls whose server, arguments, output or refusal differs. */
  tool: number
  /** Pages whose kinds, roles or tool names did not line up. */
  structure: number
}

const zero = (): CrewApiOverlayCounters => ({ pages: 0, rows: 0, text: 0, tool: 0, structure: 0 })
let counters = zero()
const told = new Set<string>()

registerModuleStateReset(() => {
  counters = zero()
  told.clear()
})

/** A copy of the counters, for tests and the real-gateway check. */
export function crewApiOverlayCounters(): CrewApiOverlayCounters {
  return { ...counters }
}

type Gap = 'text' | 'tool' | 'structure'

function count(chatId: string, gap: Gap, n = 1): void {
  counters[gap] += n
  // One line per chat per reason, with ids and counts only, never a text.
  const once = `${chatId}\n${gap}`
  if (told.has(once)) return
  told.add(once)
  // eslint-disable-next-line no-console -- intentional preview breadcrumb (ids and counts only)
  console.debug('crew_api_data: chat rows kept on /api', { chat: chatId, reason: gap, count: n })
}

/**
 * The slot's Crew API chat id when the overlay may run for it, else `null`. Decided
 * before any Crew API request. On a slot's first visit the chat id is not known yet:
 * the probe starts in the background and this read gets no overlay, so the person
 * never waits for it.
 */
export function crewApiOverlayEligible(slot: string): string | null {
  if (!readPreviewFlag(PREVIEW_CREW_API_DATA) || isLookPreviewFrame()) return null
  const id = knownCrewChatId(slot)
  if (id === undefined) {
    void probeCrewChatId(slot)
    return null
  }
  return id
}

/** What the server's `_items` makes of the `/api` rows: one entry per item. */
type Expected =
  | { kind: 'message'; role: string; text: string }
  | { kind: 'tool'; server: string; name: string; args: string; output: string | null; error: string | null }

const meta = (row: ChatMessage): Record<string, unknown> =>
  row.meta && typeof row.meta === 'object' ? row.meta as Record<string, unknown> : {}

const str = (v: unknown): string | null => (typeof v === 'string' ? v : null)

function toolEntry(row: ChatMessage): Extract<Expected, { kind: 'tool' }> {
  const m = meta(row)
  return {
    kind: 'tool',
    server: str(m.mcp_server) || 'builtin',
    name: str(m.tool_name) || stripToolRowLead(row.content),
    args: str(m.input) || '',
    output: str(m.output),
    error: null,
  }
}

/** The client twin of `crew_api_chat_items._items`, over the rows oldest first. A
 *  row that opens a turn (`opensRunTurn`, the twin of the server's
 *  `crew_timeline._opens_turn`) starts a fresh call map. Message
 *  rows are every user or assistant row with text: the server lists fewer (it
 *  leaves out notices, completion envelopes and empty replies), and the line-up
 *  skips a row it has no item for rather than mirror that rule here. */
export function expectedItems(rows: readonly ChatMessage[]): Expected[] {
  const out: Expected[] = []
  let calls = new Map<string, Extract<Expected, { kind: 'tool' }>>()
  for (const row of rows) {
    const m = meta(row)
    if (opensRunTurn(row)) calls = new Map()
    if (row.role === 'tool') {
      const kind = toolRowKind(row.content)
      if (kind === null || kind === 'approved') continue
      const call = str(m.tool_call_id) ?? ''
      const held = call ? calls.get(call) : undefined
      if (kind === 'refused') {
        const error = stripToolRowLead(row.content)
        if (held) { held.error = error; continue }
        const entry = { ...toolEntry(row), error }
        if (call) calls.set(call, entry)
        out.push(entry)
        continue
      }
      if (held) {
        // The same call again (its result landed): what the newer row holds wins.
        const newer = toolEntry(row)
        if (newer.args) held.args = newer.args
        if (newer.output) held.output = newer.output
        continue
      }
      const entry = toolEntry(row)
      if (call) calls.set(call, entry)
      out.push(entry)
      continue
    }
    if ((row.role === 'user' || row.role === 'assistant') && typeof row.content === 'string' && row.content.trim()) {
      out.push({ kind: 'message', role: row.role, text: row.content })
    }
  }
  return out
}

const itemText = (item: CrewChatItem): unknown => item.content?.[0]?.text

/** The outcome of one line-up, for the counters. */
export interface LineUp {
  rows: number
  text: number
  tool: number
  structure: boolean
}

/**
 * Line the items up with the expected entries, newest first, so the two pages meet
 * at their newest end. Where one runs out first, the older rest of the other is
 * outside the overlay, unless that side had no older page, in which case a tool or
 * item left over fails the line-up.
 */
export function lineUp(
  expected: readonly Expected[], rowsHaveMore: boolean, page: CrewChatItemsPage,
): LineUp {
  const out: LineUp = { rows: 0, text: 0, tool: 0, structure: false }
  const fail = (): LineUp => ({ ...out, structure: true })
  const items = page.items
  let e = expected.length - 1
  let i = items.length - 1
  while (i >= 0 && e >= 0) {
    const item = items[i]
    const x = expected[e]
    if (item.type === 'mcp_call') {
      // A message row the server lists no item for.
      if (x.kind === 'message') { e--; continue }
      if (item.name !== x.name) return fail()
      const same = item.server_label === x.server && item.arguments === x.args
        && (item.output ?? null) === x.output && (item.error ?? null) === x.error
      if (same) out.rows++
      else out.tool++
      e--; i--
      continue
    }
    if (item.type !== 'message' || x.kind !== 'message') return fail()
    const text = itemText(item)
    if (item.role === x.role && text === x.text) { out.rows++; e--; i--; continue }
    // Is the item an older row's, with this row one the server does not list?
    let k = e - 1
    while (k >= 0 && expected[k].kind === 'message') {
      const older = expected[k] as Extract<Expected, { kind: 'message' }>
      if (older.role === item.role && older.text === text) break
      k--
    }
    if (k >= 0 && expected[k].kind === 'message') { e--; continue }
    if (item.role === x.role) { out.text++; e--; i--; continue }
    e--
  }
  if (i >= 0 && !rowsHaveMore) return fail()
  if (e >= 0 && !page.hasMore && expected.slice(0, e + 1).some(x => x.kind === 'tool')) return fail()
  return out
}

/**
 * Check the `/api` rows against the items and count what does not line up. It only
 * counts: the page drawn is the `/api` page, and nothing here changes a row. A chat
 * with a running turn is skipped (its rows move while the items are read); the next
 * switch to it after the turn ends checks it.
 */
export function overlayRows(
  chatId: string, rows: readonly ChatMessage[], running: boolean, rowsHaveMore: boolean,
  page: CrewChatItemsPage | null,
): void {
  if (!page || running) return
  const result = lineUp(expectedItems(rows), rowsHaveMore, page)
  if (result.structure) { count(chatId, 'structure'); return }
  counters.pages++
  counters.rows += result.rows
  if (result.text) count(chatId, 'text', result.text)
  if (result.tool) count(chatId, 'tool', result.tool)
}

/** Start the items read for a slot page, beside the page read; `null` when the
 *  slot is not eligible ({@link crewApiOverlayEligible}). Nothing waits for it. */
export function startCrewApiItemsRead(slot: string): { chatId: string; read: Promise<CrewChatItemsPage | null> } | null {
  const chatId = crewApiOverlayEligible(slot)
  return chatId ? { chatId, read: readCrewChatItems(chatId) } : null
}
