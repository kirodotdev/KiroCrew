/**
 * The chat page's reads through the Crew API, behind the `crew_api_data` preview.
 *
 * Two reads, each a raw `fetch` (not `jfetch`): neither may take a place
 * among the dashboard's gated reads, journal an error the person never sees, or
 * run auth recovery, because the page never depends on them.
 *
 * - The chat-id probe: `GET /api/chat/slots/{slot}?limit=1&crew_chat_id=1`. Only the
 *   machine owner's own dashboard gets the `crew_chat_id` key back; a Shared Crew
 *   teammate, the pane relay and an app get no key, and a chat the chat list leaves
 *   out (incognito, temporary) gets `null`. Only a real id is kept per slot, until
 *   the caller may have changed. A missing id or failed probe is tried again on
 *   the next page read. The separate request leaves the page, cursor and ETag intact.
 * - The items read: the newest page of `GET /v1/crew/chats/{chat_id}/items`.
 */
import { chatSlotDetailPath } from './chatSlotPaths'
import { isLookPreviewFrame } from '../utils/lookPreview'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** One Crew API chat item, as `crew_api_chat_items._items` writes it. Every field
 *  is read as `unknown` and checked where it is used. */
export interface CrewChatItem {
  type: string
  role?: unknown
  content?: { text?: unknown }[]
  server_label?: unknown
  name?: unknown
  arguments?: unknown
  output?: unknown
  error?: unknown
  /** The row the item came from: its `ts` and, on a tool call, its `tool_call_id`. */
  crew?: { ts?: unknown; tool_call_id?: unknown }
}

/** One page only, so a read never costs more than the page the person sees. */
export const CREW_ITEMS_PAGE = 100

// Independent of the page's grace period: other readers may still share this probe.
export const CREW_CHAT_ID_PROBE_TIMEOUT_MS = 2_000

const chatIds = new Map<string, string>()
const probes = new Map<string, Promise<string | null>>()
/** Bumped on reset so an old probe can neither publish an id nor write the cache. */
let epoch = 0

export function resetCrewChatIdCache(): void {
  chatIds.clear()
  probes.clear()
  epoch += 1
}
registerModuleStateReset(resetCrewChatIdCache)

/** The slot's chat id, sharing any pending probe for that slot. Never rejects. */
export function probeCrewChatId(slot: string): Promise<string | null> {
  if (isLookPreviewFrame()) return Promise.resolve(null)
  const cached = chatIds.get(slot)
  if (cached !== undefined) return Promise.resolve(cached)
  const held = probes.get(slot)
  if (held) return held
  const started = epoch
  const ctl = new AbortController()
  let timer: ReturnType<typeof setTimeout> | undefined
  const deadline = new Promise<null>(resolve => {
    timer = setTimeout(() => { resolve(null); ctl.abort() }, CREW_CHAT_ID_PROBE_TIMEOUT_MS)
  })
  const read = (async () => {
    try {
      const r = await fetch(`${chatSlotDetailPath(slot)}?limit=1&crew_chat_id=1`, { signal: ctl.signal })
      if (!r.ok) return null
      const body = await r.json() as { crew_chat_id?: unknown } | null
      return typeof body?.crew_chat_id === 'string' && body.crew_chat_id ? body.crew_chat_id : null
    } catch {
      return null
    }
  })()
  const probe = Promise.race([read, deadline]).then(id => {
    clearTimeout(timer)
    if (epoch !== started) return null
    probes.delete(slot)
    if (id !== null) chatIds.set(slot, id)
    return id
  })
  probes.set(slot, probe)
  return probe
}

/** The newest page of the chat's items, oldest first, or `null` on any refusal
 *  (403, 404, 409 `chat_busy`, 5xx), a body that is not a list, a network error or
 *  an abort through `signal`. Never rejects. */
export async function readCrewChatItems(slot: string, chatId: string, signal?: AbortSignal): Promise<CrewChatItem[] | null> {
  const started = epoch
  try {
    const r = await fetch(
      `/v1/crew/chats/${encodeURIComponent(chatId)}/items?order=desc&limit=${CREW_ITEMS_PAGE}`,
      { signal },
    )
    if (epoch !== started) return null
    if (r.status === 404 && chatIds.get(slot) === chatId) chatIds.delete(slot)
    if (!r.ok) return null
    const body = await r.json() as { data?: unknown } | null
    if (epoch !== started || !Array.isArray(body?.data)) return null
    return (body.data as CrewChatItem[]).filter(i => i !== null && typeof i === 'object').reverse()
  } catch {
    return null
  }
}
